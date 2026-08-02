local registry = {}
local operations = {}

local valid_kinds = {query = true, mutation = true}
local valid_permissions = {
  read = true,
  plan = true,
  execute = true,
  mission = true,
  research = true,
  conversation = true,
  test = true
}

function registry.register(name, descriptor)
  name = tostring(name or "")
  if name == "" then
    error("bridge operation name is required")
  end
  if operations[name] ~= nil then
    error("duplicate bridge operation: " .. name)
  end
  if type(descriptor) ~= "table" or
    not valid_kinds[descriptor.kind] or
    not valid_permissions[descriptor.permission] or
    type(descriptor.handler) ~= "function" then
    error("invalid bridge operation descriptor: " .. name)
  end
  operations[name] = {
    name = name,
    kind = descriptor.kind,
    permission = descriptor.permission,
    idempotent = descriptor.idempotent == true,
    paginated = descriptor.paginated == true,
    cache_result = descriptor.cache_result == true,
    legacy = descriptor.legacy == true,
    handler = descriptor.handler
  }
end

function registry.lookup(name)
  return operations[tostring(name or "")]
end

function registry.dispatch(name, payload)
  local descriptor = registry.lookup(name)
  if descriptor == nil then
    return nil, "unknown bridge action: " .. tostring(name)
  end
  return descriptor.handler(payload), nil
end

function registry.descriptors(include_legacy)
  local result = {}
  for name, descriptor in pairs(operations) do
    if include_legacy or not descriptor.legacy then
      table.insert(result, {
        name = name,
        kind = descriptor.kind,
        permission = descriptor.permission,
        idempotent = descriptor.idempotent,
        paginated = descriptor.paginated,
        legacy = descriptor.legacy
      })
    end
  end
  table.sort(result, function(left, right)
    return left.name < right.name
  end)
  return result
end

return registry
