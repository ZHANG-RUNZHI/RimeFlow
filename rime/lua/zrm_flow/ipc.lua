-- zrm_flow/ipc.lua
-- 零外部依赖、零阻塞 IPC：
-- 1) 事件追加写入 %LOCALAPPDATA%\zrm-flow\events.jsonl
-- 2) 紧急撤回命令原子写入 urgent_cmd.json，由伴侣进程毫秒级 Win32 执行
-- 3) 策略表 policy_cache.lua + 实时预测表 live_predictions.lua 毫秒热加载

local M = {}

local cached_dir = nil
local cached_policy = nil
local cached_policy_ver = nil
local last_policy_check = -999

local cached_pred = nil
local cached_pred_ver = nil
local last_pred_check = -999

local cached_alive = false
local last_alive_check = -999

local function sep()
    return package.config:sub(1, 1) or "\\"
end

function M.get_data_dir()
    if cached_dir then
        return cached_dir
    end
    local s = sep()
    -- 使用 %USERPROFILE%\.zrm-flow（避免微软商店版 Python 虚拟化 LOCALAPPDATA 导致双端目录隔离）
    -- 严禁在 Weasel TSF 进程中调用 os.execute，避免同步阻塞系统输入消息循环！
    local home = os.getenv("USERPROFILE") or os.getenv("HOME")
    if home and home ~= "" then
        cached_dir = home .. s .. ".zrm-flow"
        return cached_dir
    end
    local ok, rime_api = pcall(require, "rime_api")
    if ok and rime_api and rime_api.get_user_data_dir then
        cached_dir = rime_api.get_user_data_dir() .. s .. "zrm_flow_data"
    else
        cached_dir = "."
    end
    return cached_dir
end

local function esc(str)
    str = tostring(str)
    str = str:gsub("\\", "\\\\"):gsub('"', '\\"'):gsub("\n", "\\n"):gsub("\r", "\\r"):gsub("\t", "\\t")
    return '"' .. str .. '"'
end

local function is_arr(t)
    local n = 0
    for k, _ in pairs(t) do
        if type(k) ~= "number" or k < 1 or math.floor(k) ~= k then
            return false
        end
        if k > n then
            n = k
        end
    end
    return n > 0
end

function M.json_encode(val)
    local tv = type(val)
    if val == nil then
        return "null"
    elseif tv == "boolean" then
        return val and "true" or "false"
    elseif tv == "number" then
        if val ~= val or val == math.huge or val == -math.huge then
            return "0"
        end
        return tostring(val)
    elseif tv == "string" then
        return esc(val)
    elseif tv == "table" then
        if is_arr(val) then
            local a = {}
            for i = 1, #val do
                a[i] = M.json_encode(val[i])
            end
            return "[" .. table.concat(a, ",") .. "]"
        else
            local o = {}
            for k, v in pairs(val) do
                if v ~= nil then
                    o[#o + 1] = esc(k) .. ":" .. M.json_encode(v)
                end
            end
            return "{" .. table.concat(o, ",") .. "}"
        end
    end
    return "null"
end

function M.append_event(ev)
    ev.ts = ev.ts or os.time()
    local line = M.json_encode(ev) .. "\n"
    local path = M.get_data_dir() .. sep() .. "events.jsonl"
    pcall(function()
        local f = io.open(path, "a")
        if f then
            f:write(line)
            f:close()
        end
    end)
end

function M.send_urgent_cmd(cmd)
    cmd.ts = cmd.ts or os.time()
    local payload = M.json_encode(cmd)
    local dir = M.get_data_dir()
    local s = sep()
    local tmp = dir .. s .. "urgent_cmd.tmp"
    local dst = dir .. s .. "urgent_cmd.json"
    local ok = pcall(function()
        local f = io.open(tmp, "w")
        if f then
            f:write(payload)
            f:close()
            os.remove(dst)
            os.rename(tmp, dst)
        end
    end)
    return ok
end

function M.is_companion_alive(ttl)
    ttl = ttl or 10.0
    local now = os.clock()
    if (now - last_alive_check) < 2.0 then
        return cached_alive
    end
    last_alive_check = now
    local alive = false
    pcall(function()
        local f = io.open(M.get_data_dir() .. sep() .. "heartbeat.txt", "r")
        if f then
            local ts = tonumber(f:read("*a"))
            f:close()
            if ts and math.abs(os.time() - ts) <= ttl then
                alive = true
            end
        end
    end)
    cached_alive = alive
    return alive
end

local function load_seed_policy()
    local ok, mod = pcall(require, "zrm_flow.policy_cache")
    if ok and type(mod) == "table" then
        return mod
    end
    return {
        version = 0,
        settings = {},
        l4_whitelist = {},
        l2_rules = {},
        blacklist = {},
        domain_terms = {},
        pin_words = {},
        context_l4 = {},
        word_stats = {},
        typo_map = {},
    }
end

function M.get_policy(interval)
    interval = interval or 1.2
    local now = os.clock()
    if cached_policy and (now - last_policy_check) < interval then
        return cached_policy
    end
    last_policy_check = now

    local dir, s = M.get_data_dir(), sep()
    local disk_ver = nil
    pcall(function()
        local f = io.open(dir .. s .. "policy_version.txt", "r")
        if f then
            disk_ver = f:read("*l")
            f:close()
        end
    end)
    if disk_ver and disk_ver ~= cached_policy_ver then
        local ok, loaded = pcall(function()
            local chunk = loadfile(dir .. s .. "policy_cache.lua")
            return chunk and chunk() or nil
        end)
        if ok and type(loaded) == "table" then
            cached_policy = loaded
            cached_policy_ver = disk_ver
            return cached_policy
        end
    end
    if not cached_policy then
        cached_policy = load_seed_policy()
    end
    return cached_policy
end

function M.get_live_predictions()
    local now = os.clock()
    if (now - last_pred_check) >= 0.05 then
        last_pred_check = now
        local dir, s = M.get_data_dir(), sep()
        local disk_ver = nil
        pcall(function()
            local f = io.open(dir .. s .. "live_pred_ver.txt", "r")
            if f then
                disk_ver = f:read("*l")
                f:close()
            end
        end)
        if disk_ver and disk_ver ~= cached_pred_ver then
            local ok, loaded = pcall(function()
                local chunk = loadfile(dir .. s .. "live_predictions.lua")
                return chunk and chunk() or nil
            end)
            if ok and type(loaded) == "table" then
                cached_pred = loaded
                cached_pred_ver = disk_ver
            end
        end
    end
    if cached_pred then
        local ts = tonumber(cached_pred.ts) or 0
        local ttl = tonumber(cached_pred.ttl) or 25
        if math.abs(os.time() - ts) <= ttl then
            return cached_pred
        end
    end
    return nil
end

return M
