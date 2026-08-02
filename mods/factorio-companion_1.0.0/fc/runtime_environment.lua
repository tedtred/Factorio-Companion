local environment = {}

setmetatable(environment, {__index = _G})

return environment
