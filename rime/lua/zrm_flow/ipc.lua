-- File-based IPC. The keyboard never calls a model or waits for the companion.
local M = {}

local cached_dir = nil
local cached_policy = nil
local cached_policy_ver = nil
local last_policy_check = -999

local cached_pred = nil
local cached_pred_ver = nil
local last_pred_check = -999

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

function M.get_scope()
    local f = io.open(M.get_data_dir() .. sep() .. "scope.txt", "r")
    if not f then return "" end
    local token = f:read("*l") or ""
    f:close()
    return token
end

function M.append_event(ev)
    if type(ev.scope) ~= "string" or ev.scope == "" then return end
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

-- A warm session may skip several exports between checks. Parse only the
-- contiguous suffix starting at our revision, validate it, then apply it.
-- Replacing the English map also invalidates the processor's prefix index.
local function apply_changes(path, target)
    if not cached_policy_ver or not cached_policy then return false end
    local file=io.open(path,"rb")
    if not file then return false end
    local data=file:read(32769)
    file:close()
    if not data or #data>32768 then return false end
    local pos,revision,edits=1,cached_policy_ver,{}
    while pos<=#data do
        local from,to,n,body=data:match("^(%d+) (%d+) (%d+)\n()",pos)
        if not body then return false end
        pos=body+tonumber(n)
        if pos>#data+1 or pos<=body then return false end
        if from==revision then
            local chunk=load(data:sub(body,pos-1),"policy changes","t",{})
            if not chunk then return false end
            local rows=chunk()
            if type(rows)~="table" or #rows==0 then return false end
            for _,row in ipairs(rows) do
                if type(row)~="table" or type(row[2])~="string" or
                    type(cached_policy[row[1]])~="table" then return false end
                edits[#edits+1]=row
            end
            revision=to
        elseif #edits>0 then
            return false
        end
    end
    if revision~=target or #edits==0 then return false end
    local english
    for _,row in ipairs(edits) do
        local name,key,value=row[1],row[2],row[3]
        if name=="english_habits" and not english then
            english={}
            for code,habit in pairs(cached_policy.english_habits) do english[code]=habit end
            cached_policy.english_habits=english
        end
        cached_policy[name][key]=value
    end
    cached_policy.version=tonumber(target)
    return true
end

function M.get_policy(interval)
    interval = interval or 1.2
    local now = os.clock()
    if cached_policy and (now - last_policy_check) < interval then
        return cached_policy
    end
    last_policy_check = now
    local base=M.get_data_dir() .. sep()
    local f=io.open(base.."policy_version.txt","r")
    local disk_ver
    if f then
        disk_ver=f:read("*l")
        f:close()
    end
    if disk_ver and disk_ver:match("^%d+$") and disk_ver~=cached_policy_ver then
        local ok,updated=pcall(apply_changes,base.."policy_changes.dat",disk_ver)
        if ok and updated then
            cached_policy_ver=disk_ver
        else
            -- Cold start, older daemon, history gap, or a deliberately full refresh.
            local loaded,policy=pcall(function()
                local chunk=loadfile(base.."policy_cache.lua")
                return chunk and chunk()
            end)
            if loaded and type(policy)=="table" and tostring(policy.version)==disk_ver then
                cached_policy,cached_policy_ver=policy,disk_ver
            end
        end
    end
    if not cached_policy then cached_policy=load_seed_policy() end
    return cached_policy
end

function M.invalidate_predictions()
    -- Keep the version, so the just-consumed hint is not read back while
    -- Python is still processing this commit or edit.
    cached_pred = nil
    last_pred_check = -999
end

function M.get_live_predictions(scope)
    scope = scope or M.get_scope()
    if scope == "" then return nil end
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
    if cached_pred and cached_pred.scope == scope then
        local ts = tonumber(cached_pred.ts) or 0
        local ttl = tonumber(cached_pred.ttl) or 25
        if math.abs(os.time() - ts) <= ttl then
            return cached_pred
        end
    end
    return nil
end

local counter=0
function M.nonce()
    counter=counter+1
    return tostring(os.time()).."-"..tostring(math.floor(os.clock()*1000)).."-"..counter
end

function M.prefetch(scope,prefix,words)
    if type(scope)~="string" or scope=="" then return end
    local nonce=M.nonce()
    local f=io.open(M.get_data_dir()..sep().."conditional.req","wb")
    if not f then return end
    f:write(M.json_encode({scope=scope,nonce=nonce,prefix=prefix,words=words}),"\n")
    f:close()
    return {scope=scope,nonce=nonce,prefix=prefix}
end

local reader=nil
function M.whole_word(scope,req,raw)
    if not req or req.scope~=scope or raw:sub(1,-2)~=req.prefix then return end
    if not reader then
        reader=io.open(M.get_data_dir()..sep().."conditional.tsv","rb")
        if not reader then return end
        reader:setvbuf("no")
    end
    reader:seek("set",0)
    local data=reader:read(8192)
    local n=data and tonumber(data:sub(1,4))
    if not n or n<=0 or #data<4+n*2 or data:sub(5,4+n)~=data:sub(5+n,4+2*n) then return end
    data=data:sub(5,4+n)
    local sc,nonce,ts,model,gap,ms=data:match("^([^\t]+)\t([^\t]+)\t(%d+)\t([^\t]+)\t([%d.]+)\t([%d.]+)\n")
    if sc~=scope or nonce~=req.nonce or not tonumber(ts) or not tonumber(gap)
        or math.abs(os.time()-tonumber(ts))>1 then return end
    local groups={}
    for c,w,v in data:gmatch("\n([a-z]+)\t([^\n\t]+)\t([%d.%-]+)") do
        groups[c]=groups[c] or {}
        groups[c][w]=tonumber(v)
    end
    return {model=model,gap=tonumber(gap),ms=tonumber(ms),groups=groups}
end

return M
