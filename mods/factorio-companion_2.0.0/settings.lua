data:extend({
  {
    type = "string-setting",
    name = "fc-bridge-secret",
    setting_type = "runtime-global",
    default_value = "",
    allow_blank = true,
    order = "a"
  },
  {
    type = "int-setting",
    name = "fc-max-workers-per-player-surface",
    setting_type = "runtime-global",
    default_value = 2,
    minimum_value = 1,
    maximum_value = 8,
    order = "b"
  }
})
