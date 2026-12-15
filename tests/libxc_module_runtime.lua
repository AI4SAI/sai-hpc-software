-- Exercise generated module routing without loading libraries or claiming hardware tests.
local function check(file, partition, model, action, expect_error, expected_root)
    local values = {}
    local env = setmetatable({
        help = function() end,
        conflict = function() end,
        mode = function() return action end,
        LmodError = error,
        pathJoin = function(...) return table.concat({...}, "/") end,
        pushenv = function(key, value) values[key] = value end,
        prepend_path = function() end,
        os = {getenv = function(key)
            assert(key == "SLURM_JOB_PARTITION")
            return partition
        end},
        io = {open = function(path)
            assert(path == "/proc/cpuinfo")
            return {read = function() return "model name : " .. model .. "\n" end,
                    close = function() end}
        end}
    }, {__index = _G})
    local chunk = assert(loadfile(file, "t", env))
    local ok, message = pcall(chunk)
    if expect_error then
        assert(not ok and message:find(expect_error, 1, true), tostring(message))
    else
        assert(ok, message)
        assert(values.LIBXC_ROOT == expected_root, tostring(values.LIBXC_ROOT))
    end
end

for index, backend in ipairs({"cpu", "cuda"}) do
    local root = "/opt/devtools/libxc/7.2.1/8A100M40/" .. backend .. "-gnu13"
    check(arg[index], "8A100M80", "CPU-A", "load", nil, root)
    check(arg[index], "8A100M40", "CPU-A", "load", nil, root)
    check(arg[index], "8A100M80", "CPU-B", "load", "CPU differs")
    check(arg[index], "UNKNOWN", "CPU-A", "load", "supported Slurm partition")
    check(arg[index], nil, "CPU-A", "load", "supported Slurm partition")
    check(arg[index], "8A100M80", "CPU-B", "unload", nil, root)
end
print("PASS: CPU/CUDA alias routing, mismatch refusal and unload (12 cases)")
