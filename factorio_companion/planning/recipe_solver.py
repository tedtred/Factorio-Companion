"""General production solver driven only by live prototype data.

The solver answers "which recipes, at what rates, turn the materials I have
into the materials I want" for any recipe set the running game exports. It is
a small exact linear program, the same formulation planner mods such as
Factory Planner and Helmod use, so the general cases fall out of one model:

* several products per recipe, with byproducts credited to other consumers
  and any remainder reported as surplus,
* chance products and ranged yields, planned at their long-run average,
* loops and catalysts such as Kovarex or coal liquefaction,
* a choice between alternative recipes for the same material,
* fluid temperatures, where a consumer only accepts a supply inside its
  temperature window.

Arithmetic uses :class:`fractions.Fraction`, so the same catalog and request
always produce the same rates on every machine. No item, fluid, recipe or
machine name appears in this module.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction

from .catalog import PrototypeCatalog, RecipeIngredient, RecipeProduct, RecipeSpec

Material = tuple[str, str]
"""A material identity: ``(kind, name)`` where kind is ``item`` or ``fluid``."""

_IMPORT_COST = Fraction(1)
_ALTERNATIVE_STEP = Fraction(1, 100)
_SURPLUS_COST = Fraction(1, 1000)
_RECIPE_COST = Fraction(1, 1_000_000)
_UNRESOLVED_COST = Fraction(1_000_000)
# Failing at a craftable material costs far more than failing at a leaf, so
# an impossible request is always reported at its root cause.
_UNCRAFTED_COST = Fraction(10**15)
_MAX_RECIPES = 600


class ProductionSolverError(ValueError):
    """The request cannot be met with the recipes the game currently allows."""


@dataclass(frozen=True)
class FluidSupply:
    """A registered fluid source and the temperature window it delivers."""

    minimum_temperature: float | None = None
    maximum_temperature: float | None = None


@dataclass(frozen=True)
class TemperatureBinding:
    """Which supply satisfies one temperature-constrained fluid ingredient."""

    recipe: str
    fluid: str
    minimum_temperature: float | None
    maximum_temperature: float | None
    source: str
    source_temperature: float | None
    rate_per_minute: float


@dataclass(frozen=True)
class ProductionSolution:
    """Solved rates, all per minute.

    ``recipes`` is ordered so every recipe appears after the recipes that feed
    it wherever the graph allows, which is the order a builder wants.
    """

    recipes: tuple[RecipeSpec, ...]
    crafts_per_minute: dict[str, float]
    exact_crafts_per_minute: dict[str, Fraction]
    imports: dict[Material, float]
    surpluses: dict[Material, float]
    targets: dict[Material, float]
    primary_products: dict[str, Material]
    temperature_bindings: tuple[TemperatureBinding, ...] = ()
    used_alternatives: bool = False
    notes: tuple[str, ...] = ()

    @property
    def item_imports(self) -> dict[str, float]:
        return {
            name: rate
            for (kind, name), rate in sorted(self.imports.items())
            if kind == "item"
        }

    @property
    def fluid_imports(self) -> dict[str, float]:
        return {
            name: rate
            for (kind, name), rate in sorted(self.imports.items())
            if kind == "fluid"
        }

    def byproducts(self) -> dict[Material, float]:
        """Surplus the factory must store, export or void to keep running."""
        return {
            material: rate
            for material, rate in sorted(self.surpluses.items())
            if rate > 1e-9
        }

    def to_dict(self) -> dict[str, object]:
        def keyed(values: Mapping[Material, float]) -> list[dict[str, object]]:
            return [
                {"type": kind, "name": name, "rate_per_minute": rate}
                for (kind, name), rate in sorted(values.items())
            ]

        return {
            "recipes": [
                {
                    "recipe": recipe.name,
                    "crafts_per_minute": self.crafts_per_minute[recipe.name],
                    "primary_product": self.primary_products[recipe.name][1],
                }
                for recipe in self.recipes
            ],
            "imports": keyed(self.imports),
            "byproducts": keyed(self.byproducts()),
            "targets": keyed(self.targets),
            "temperature_bindings": [
                {
                    "recipe": value.recipe,
                    "fluid": value.fluid,
                    "minimum_temperature": value.minimum_temperature,
                    "maximum_temperature": value.maximum_temperature,
                    "source": value.source,
                    "source_temperature": value.source_temperature,
                    "rate_per_minute": value.rate_per_minute,
                }
                for value in self.temperature_bindings
            ],
            "used_alternatives": self.used_alternatives,
            "notes": list(self.notes),
        }


@dataclass
class _Problem:
    """Sparse equality-form linear program: minimise c.x with A.x = b, x >= 0."""

    columns: list[str] = field(default_factory=list)
    costs: list[Fraction] = field(default_factory=list)
    rows: dict[str, dict[int, Fraction]] = field(default_factory=dict)
    demand: dict[str, Fraction] = field(default_factory=dict)

    def row(self, name: str) -> dict[int, Fraction]:
        return self.rows.setdefault(name, {})

    def column(self, name: str, cost: Fraction) -> int:
        self.columns.append(name)
        self.costs.append(cost)
        return len(self.columns) - 1

    def add(self, row: str, column: int, value: Fraction) -> None:
        if value == 0:
            return
        entries = self.row(row)
        entries[column] = entries.get(column, Fraction(0)) + value
        if entries[column] == 0:
            del entries[column]


def _fraction(value: float) -> Fraction:
    return Fraction(str(float(value))).limit_denominator(1_000_000)


def _net_amounts(recipe: RecipeSpec) -> dict[tuple[str, str, float | None], Fraction]:
    """Net yield per craft keyed by (kind, name, product temperature)."""
    result: dict[tuple[str, str, float | None], Fraction] = {}
    for product in recipe.products:
        key = (product.type, product.name, _product_temperature(product))
        result[key] = result.get(key, Fraction(0)) + _fraction(
            product.expected_amount
        )
    return result


def _product_temperature(product: RecipeProduct) -> float | None:
    return product.temperature if product.type == "fluid" else None


def _ingredient_window(
    ingredient: RecipeIngredient,
) -> tuple[float | None, float | None]:
    if ingredient.type != "fluid":
        return (None, None)
    return (ingredient.minimum_temperature, ingredient.maximum_temperature)


def _within(
    temperature: float | None,
    window: tuple[float | None, float | None],
) -> bool:
    low, high = window
    if low is None and high is None:
        return True
    if temperature is None:
        return False
    if low is not None and temperature < low - 1e-9:
        return False
    return not (high is not None and temperature > high + 1e-9)


def _variant_row(kind: str, name: str, temperature: float | None) -> str:
    if kind != "fluid" or temperature is None:
        return f"{kind}:{name}"
    return f"{kind}:{name}@{temperature:g}"


def _window_text(window: tuple[float | None, float | None]) -> str:
    low, high = window
    if low is not None and high is not None:
        return f"between {low:g} and {high:g} degrees"
    if low is not None:
        return f"at {low:g} degrees or hotter"
    if high is not None:
        return f"at {high:g} degrees or cooler"
    return "at any temperature"


def solve_production(
    catalog: PrototypeCatalog,
    targets: Mapping[Material, float],
    *,
    item_terminals: Iterable[str] = (),
    fluid_terminals: Mapping[str, FluidSupply] | Iterable[str] = (),
    craft_fluids: bool = True,
    recipe_overrides: Mapping[str, str] | None = None,
    recipe_allowed: Callable[[RecipeSpec], bool] | None = None,
    allow_alternatives: bool = True,
) -> ProductionSolution:
    """Solve recipe rates for ``targets`` (material -> amount per minute).

    ``item_terminals`` and ``fluid_terminals`` are materials the player
    already supplies; the solver imports them and never crafts them. A
    material with no usable recipe is imported as a raw input. With
    ``craft_fluids`` off, fluids must come from a terminal.

    The planner's preferred recipe for each material is tried first. Only when
    that leaves something impossible are alternative recipes considered, so
    plans for ordinary chains do not change when a mod adds side recipes.
    """
    clean_targets = {
        (str(kind), str(name)): float(rate)
        for (kind, name), rate in targets.items()
        if float(rate) > 0
    }
    if not clean_targets:
        raise ProductionSolverError("production needs a target and a positive rate")
    supplies: dict[str, FluidSupply] = (
        {str(name): value for name, value in fluid_terminals.items()}
        if isinstance(fluid_terminals, Mapping)
        else {str(name): FluidSupply() for name in fluid_terminals}
    )
    request = _Request(
        catalog,
        clean_targets,
        frozenset(str(value) for value in item_terminals),
        supplies,
        craft_fluids,
        dict(recipe_overrides or {}),
        recipe_allowed,
    )
    first = request.solve(alternatives=False)
    if not first.unresolved or not allow_alternatives:
        return first.finish()
    second = request.solve(alternatives=True)
    if not second.unresolved or second.only_missing_supplies:
        # Either solved, or blocked only by supplies the player can register.
        return second.finish()
    return first.finish()


@dataclass
class _Attempt:
    request: _Request
    alternatives: bool
    recipes: dict[str, RecipeSpec]
    rates: dict[str, Fraction]
    imports: dict[str, Fraction]
    surpluses: dict[str, Fraction]
    transfers: dict[tuple[str, str], Fraction]
    unresolved: dict[str, Fraction]
    row_material: dict[str, tuple[str, str, float | None]]
    demand_rows: dict[str, tuple[str, str, tuple[float | None, float | None]]]
    primary: dict[str, Material]

    @property
    def only_missing_supplies(self) -> bool:
        return all(
            row in self.row_material
            and not self.request.candidates(
                self.row_material[row][0], self.row_material[row][1], True
            )
            for row in self.unresolved
        )

    def finish(self) -> ProductionSolution:
        if self.unresolved:
            raise ProductionSolverError(self.request.explain(self))
        return self.request.build(self)


@dataclass
class _Request:
    catalog: PrototypeCatalog
    targets: dict[Material, float]
    item_terminals: frozenset[str]
    fluid_supplies: dict[str, FluidSupply]
    craft_fluids: bool
    overrides: dict[str, str]
    recipe_allowed: Callable[[RecipeSpec], bool] | None

    def is_terminal(self, kind: str, name: str) -> bool:
        if kind == "fluid":
            return name in self.fluid_supplies
        return name in self.item_terminals

    def candidates(self, kind: str, name: str, alternatives: bool) -> list[RecipeSpec]:
        if self.is_terminal(kind, name):
            return []
        if kind == "fluid" and not self.craft_fluids:
            return []
        override = self.overrides.get(name)
        if override:
            recipe = self.catalog.recipes.get(override)
            if recipe is None or not recipe.enabled:
                raise ProductionSolverError(
                    f"recipe {override} chosen for {name} is not unlocked"
                )
            return [recipe]
        values = [
            recipe
            for recipe in self.catalog.recipes_for_product(name, kind)
            if self.recipe_allowed is None or self.recipe_allowed(recipe)
        ]
        return values if alternatives else values[:1]

    def supply_temperature(self, fluid: str) -> tuple[float | None, float | None]:
        supply = self.fluid_supplies.get(fluid, FluidSupply())
        default = self.default_temperature(fluid)
        low = supply.minimum_temperature
        high = supply.maximum_temperature
        if low is None and high is None:
            return (default, default)
        return (low if low is not None else high, high if high is not None else low)

    def default_temperature(self, fluid: str) -> float | None:
        spec = self.catalog.fluids.get(fluid)
        return spec.default_temperature if spec is not None else None

    def supply_fits(
        self,
        fluid: str,
        window: tuple[float | None, float | None],
    ) -> bool:
        low, high = self.supply_temperature(fluid)
        return _within(low, window) and _within(high, window)

    def solve(self, *, alternatives: bool) -> _Attempt:
        recipes: dict[str, RecipeSpec] = {}
        rank: dict[str, int] = {}
        primary: dict[str, Material] = {}
        queue: list[Material] = sorted(self.targets)
        seen: set[Material] = set()
        while queue:
            kind, name = queue.pop(0)
            if (kind, name) in seen:
                continue
            seen.add((kind, name))
            for position, recipe in enumerate(
                self.candidates(kind, name, alternatives)
            ):
                if recipe.name not in recipes:
                    if len(recipes) >= _MAX_RECIPES:
                        raise ProductionSolverError(
                            "the recipe graph for this request is too large; "
                            "register more inputs so fewer materials are crafted"
                        )
                    recipes[recipe.name] = recipe
                    rank[recipe.name] = position
                    primary[recipe.name] = (kind, name)
                    for ingredient in recipe.ingredients:
                        queue.append((ingredient.type, ingredient.name))
                else:
                    rank[recipe.name] = min(rank[recipe.name], position)

        tempered = {
            product.name
            for recipe in recipes.values()
            for product in recipe.products
            if _product_temperature(product) is not None
        }
        problem = _Problem()
        row_material: dict[str, tuple[str, str, float | None]] = {}
        demand_rows: dict[
            str, tuple[str, str, tuple[float | None, float | None]]
        ] = {}
        variants: dict[Material, set[float | None]] = {}
        any_rows: dict[str, str] = {}

        def touch(kind: str, name: str, temperature: float | None) -> str:
            row = _variant_row(kind, name, temperature)
            problem.row(row)
            row_material[row] = (kind, name, temperature)
            variants.setdefault((kind, name), set()).add(temperature)
            return row

        def consume_row(kind: str, name: str) -> str:
            """Row an unconstrained consumer draws from.

            A fluid made at several temperatures gets a separate mixing row,
            so a temperature-constrained consumer can never be fed through
            the pool by a supply outside its window.
            """
            base = touch(kind, name, None)
            if kind != "fluid" or name not in tempered:
                return base
            row = f"any:{name}"
            problem.row(row)
            any_rows[row] = name
            return row

        recipe_column: dict[str, int] = {}
        for recipe_name in sorted(recipes):
            recipe = recipes[recipe_name]
            column = problem.column(
                f"recipe:{recipe_name}",
                _RECIPE_COST * _fraction(recipe.energy)
                + _ALTERNATIVE_STEP * rank[recipe_name],
            )
            recipe_column[recipe_name] = column
            for (kind, name, temperature), amount in _net_amounts(recipe).items():
                problem.add(touch(kind, name, temperature), column, amount)
            for ingredient in recipe.ingredients:
                window = _ingredient_window(ingredient)
                if window == (None, None):
                    problem.add(
                        consume_row(ingredient.type, ingredient.name),
                        column,
                        -_fraction(ingredient.amount),
                    )
                    continue
                low, high = window
                touch("fluid", ingredient.name, None)
                row = (
                    f"need:{ingredient.name}"
                    f"[{'' if low is None else f'{low:g}'},"
                    f"{'' if high is None else f'{high:g}'}]"
                )
                problem.row(row)
                demand_rows[row] = ("fluid", ingredient.name, window)
                problem.add(row, column, -_fraction(ingredient.amount))
        for (kind, name), rate in self.targets.items():
            problem.demand[consume_row(kind, name)] = _fraction(rate)

        imports: dict[str, int] = {}
        surpluses: dict[str, int] = {}
        transfers: dict[tuple[str, str], int] = {}
        unresolved: dict[str, int] = {}

        def feed(source_row: str, row: str) -> None:
            transfer = problem.column(f"feed:{source_row}>{row}", Fraction(0))
            problem.add(source_row, transfer, Fraction(-1))
            problem.add(row, transfer, Fraction(1))
            transfers[(source_row, row)] = transfer

        for row in sorted(row_material):
            kind, name, temperature = row_material[row]
            surpluses[row] = problem.column(f"surplus:{row}", _SURPLUS_COST)
            problem.add(row, surpluses[row], Fraction(-1))
            if temperature is not None:
                continue
            if self.is_terminal(kind, name) or (
                kind == "item" and not self.candidates(kind, name, alternatives)
            ):
                imports[row] = problem.column(f"import:{row}", _IMPORT_COST)
                problem.add(row, imports[row], Fraction(1))
            else:
                unresolved[row] = problem.column(
                    f"unresolved:{row}",
                    _UNCRAFTED_COST
                    if self.candidates(kind, name, alternatives)
                    else _UNRESOLVED_COST,
                )
                problem.add(row, unresolved[row], Fraction(1))

        for row in sorted(any_rows):
            for temperature in sorted(
                variants[("fluid", any_rows[row])],
                key=lambda value: (value is not None, value or 0.0),
            ):
                feed(_variant_row("fluid", any_rows[row], temperature), row)

        for row in sorted(demand_rows):
            _kind, name, window = demand_rows[row]
            for temperature in sorted(
                variants.get(("fluid", name), set()),
                key=lambda value: (value is not None, value or 0.0),
            ):
                if temperature is None:
                    # The base row holds the registered supply, or products
                    # with no stated temperature, which leave at the default.
                    fits = (
                        self.supply_fits(name, window)
                        if self.is_terminal("fluid", name)
                        else _within(self.default_temperature(name), window)
                    )
                else:
                    fits = _within(temperature, window)
                if fits:
                    feed(_variant_row("fluid", name, temperature), row)
            unresolved[row] = problem.column(f"unresolved:{row}", _UNRESOLVED_COST)
            problem.add(row, unresolved[row], Fraction(1))

        values = _simplex(problem)
        return _Attempt(
            self,
            alternatives,
            recipes,
            {
                name: values[column]
                for name, column in recipe_column.items()
                if values[column] > 0
            },
            {row: values[column] for row, column in imports.items() if values[column] > 0},
            {
                row: values[column]
                for row, column in surpluses.items()
                if values[column] > 0
            },
            {
                key: values[column]
                for key, column in transfers.items()
                if values[column] > 0
            },
            {
                row: values[column]
                for row, column in unresolved.items()
                if values[column] > 0
            },
            row_material,
            demand_rows,
            primary,
        )

    def explain(self, attempt: _Attempt) -> str:
        problems: list[str] = []
        for row, rate in sorted(attempt.unresolved.items()):
            if row in attempt.demand_rows:
                _kind, name, window = attempt.demand_rows[row]
                consumers = sorted(
                    recipe.name
                    for recipe in attempt.recipes.values()
                    if any(
                        value.name == name and _ingredient_window(value) == window
                        for value in recipe.ingredients
                    )
                )
                have = ""
                if self.is_terminal("fluid", name):
                    low, high = self.supply_temperature(name)
                    have = (
                        f"; the registered {name} supply is "
                        + (
                            "of unknown temperature"
                            if low is None
                            else f"{low:g} degrees"
                            if low == high
                            else f"{low:g} to {high:g} degrees"
                        )
                    )
                problems.append(
                    f"{', '.join(consumers) or 'a recipe'} needs {float(rate):g}/min "
                    f"of {name} {_window_text(window)}{have}"
                )
                continue
            kind, name, _temperature = attempt.row_material[row]
            if kind == "fluid" and not self.craft_fluids:
                problems.append(
                    f"registered fluid endpoint required for {name}: "
                    f"{float(rate):g}/min"
                )
            elif kind == "fluid" and not self.candidates(kind, name, True):
                problems.append(
                    f"registered fluid endpoint required for {name}: "
                    f"{float(rate):g}/min (no unlocked recipe makes it)"
                )
            else:
                problems.append(
                    f"no unlocked recipe can supply {float(rate):g}/min of {name}"
                )
        return "; ".join(problems)

    def build(self, attempt: _Attempt) -> ProductionSolution:
        active = {name: attempt.recipes[name] for name in attempt.rates}
        producers: dict[Material, list[str]] = {}
        for name in sorted(active):
            for product in active[name].products:
                producers.setdefault((product.type, product.name), []).append(name)

        order: list[str] = []
        visited: set[str] = set()

        def visit(material: Material) -> None:
            names = producers.get(material, [])
            preferred = [
                name for name in names if attempt.primary.get(name) == material
            ]
            for name in preferred or names:
                if name in visited:
                    continue
                visited.add(name)
                order.append(name)
                for ingredient in active[name].ingredients:
                    visit((ingredient.type, ingredient.name))

        for material in self.targets:
            visit(material)
        for name in sorted(active):
            if name not in visited:
                visited.add(name)
                order.append(name)
                for ingredient in active[name].ingredients:
                    visit((ingredient.type, ingredient.name))
        order.reverse()

        def collect(values: Mapping[str, Fraction]) -> dict[Material, float]:
            result: dict[Material, float] = {}
            for row, rate in sorted(values.items()):
                kind, name, _temperature = attempt.row_material[row]
                result[(kind, name)] = result.get((kind, name), 0.0) + float(rate)
            return result

        bindings: list[TemperatureBinding] = []
        for (source_row, row), rate in sorted(attempt.transfers.items()):
            if row not in attempt.demand_rows:
                continue
            _kind, name, window = attempt.demand_rows[row]
            _source_kind, _source_name, temperature = attempt.row_material[source_row]
            imported = temperature is None and source_row in attempt.imports
            source_temperature = (
                self.supply_temperature(name)[0]
                if imported
                else temperature
                if temperature is not None
                else self.default_temperature(name)
            )
            for recipe_name in order:
                for ingredient in active[recipe_name].ingredients:
                    if (
                        ingredient.name == name
                        and _ingredient_window(ingredient) == window
                    ):
                        bindings.append(
                            TemperatureBinding(
                                recipe_name,
                                name,
                                window[0],
                                window[1],
                                "registered-supply" if imported else "recipe",
                                source_temperature,
                                float(rate),
                            )
                        )
        notes: list[str] = []
        for (kind, name), rate in collect(attempt.surpluses).items():
            if rate > 1e-9:
                notes.append(
                    f"{rate:g}/min of {kind} {name} is left over as a byproduct"
                )
        chance = sorted(
            {
                product.name
                for recipe in active.values()
                for product in recipe.products
                if product.probability < 1
                or (
                    product.amount_min is not None
                    and product.amount_min != product.amount_max
                )
            }
        )
        if chance:
            notes.append(
                "chance-based yields are planned at their long-run average: "
                + ", ".join(chance)
            )
        return ProductionSolution(
            tuple(active[name] for name in order),
            {name: float(attempt.rates[name]) for name in order},
            {name: attempt.rates[name] for name in order},
            collect(attempt.imports),
            collect(attempt.surpluses),
            dict(self.targets),
            {name: attempt.primary[name] for name in order},
            tuple(bindings),
            attempt.alternatives,
            tuple(notes),
        )


def _simplex(problem: _Problem) -> list[Fraction]:
    """Exact two-phase simplex with Bland's rule over sparse rows.

    Bland's rule cannot cycle under exact arithmetic, and every choice is made
    by lowest index, so the result is fully deterministic.
    """
    row_names = sorted(problem.rows)
    count = len(problem.columns)
    rows: list[dict[int, Fraction]] = []
    rhs: list[Fraction] = []
    basis: list[int] = []
    for index, name in enumerate(row_names):
        entries = dict(problem.rows[name])
        value = problem.demand.get(name, Fraction(0))
        if value < 0:
            entries = {column: -amount for column, amount in entries.items()}
            value = -value
        entries[count + index] = Fraction(1)
        rows.append(entries)
        rhs.append(value)
        basis.append(count + index)
    total = count + len(rows)

    def run(costs: list[Fraction], limit: int) -> None:
        reduced = list(costs)
        for index, column in enumerate(basis):
            factor = reduced[column]
            if factor == 0:
                continue
            for other, amount in rows[index].items():
                reduced[other] -= factor * amount
        while True:
            entering = next(
                (column for column in range(limit) if reduced[column] < 0),
                None,
            )
            if entering is None:
                return
            leaving = -1
            best: Fraction | None = None
            for index, entries in enumerate(rows):
                amount = entries.get(entering)
                if amount is None or amount <= 0:
                    continue
                ratio = rhs[index] / amount
                if (
                    best is None
                    or ratio < best
                    or (ratio == best and basis[index] < basis[leaving])
                ):
                    best = ratio
                    leaving = index
            if leaving < 0:
                raise ProductionSolverError(
                    "the recipe set has an unbounded free loop; cannot plan it"
                )
            pivot = rows[leaving][entering]
            rows[leaving] = {
                column: amount / pivot for column, amount in rows[leaving].items()
            }
            rhs[leaving] /= pivot
            pivot_row = rows[leaving]
            for index, entries in enumerate(rows):
                if index == leaving:
                    continue
                factor = entries.get(entering)
                if not factor:
                    continue
                for column, amount in pivot_row.items():
                    updated = entries.get(column, Fraction(0)) - factor * amount
                    if updated == 0:
                        entries.pop(column, None)
                    else:
                        entries[column] = updated
                rhs[index] -= factor * rhs[leaving]
            factor = reduced[entering]
            if factor != 0:
                for column, amount in pivot_row.items():
                    reduced[column] -= factor * amount
            basis[leaving] = entering

    run([Fraction(0)] * count + [Fraction(1)] * len(rows), total)
    if any(
        rhs[index] > 0 for index, column in enumerate(basis) if column >= count
    ):
        raise ProductionSolverError("the request has no feasible production plan")
    run(list(problem.costs) + [Fraction(0)] * len(rows), count)
    values = [Fraction(0)] * count
    for index, column in enumerate(basis):
        if column < count:
            values[column] = rhs[index]
    return values
