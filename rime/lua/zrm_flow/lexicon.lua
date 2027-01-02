-- Compact fallback examples. Optional full shards live outside the schema
-- in the companion's lexicon/ directory. No dictionary scan per keystroke.
local ipc = require("zrm_flow.ipc")
local keys = require("zrm_flow.keys")
local M = {}
local seed = {
    jntm={{"今天",501272}}, zeli={{"这里",400000}}, tmqi={{"天气",492855}},
    hfhk={{"很好",300000}}, wjsh={{"晚上",400000}}, yiqi={{"一起",400000}},
    cifj={{"吃饭",300000}}, detm={{"的天",1111}}, deqt={{"的确",220000}},
    deti={{"得体",20000}}, dedk={{"得到",500000}}, detmduhb={{"得天独厚",64300}},
    tshw={{"通话",154220},{"童话",138260},{"同化",22530}},
    tshs={{"通红",42280}}, sijx={{"世界",500000}}, sijm={{"时间",504677},{"事件",500566},{"实践",500546}},
    tshwsijx={{"童话世界",10890}}, tshwsijm={{"通话时间",66030}},
    zoyi={{"座椅",175015},{"桌椅",41615}}, zoyige={{"做一个",192010}},
    gkdu={{"高度",500444}}, yige={{"一个",508964}}, leyi={{"乐意",69065}},
    leyige={{"了一个",1111}}, wzsfme={{"为什么",500907}}, surufa={{"输入法",121505}},
    suru={{"输入",500844}}, yicr={{"遗传",143645},{"一串",58660}},
    shbj={{"上班",316475}}, shbh={{"上榜",49710}}, qrli={{"权利",200000},{"权力",200000}},
    drxn={{"短信",500402}}, dsxi={{"东西",500000}}, dusu={{"读书",200000}},
    tsbu={{"同步",200000}}, tbsu={{"投诉",200000}}, xtxc={{"学校",200000}},
    xxtc={{"协调",200000}}, anqr={{"安全",300000}}, qunm={{"去年",300000}},
}
local prefixes = {}
for code,rows in pairs(seed) do
    for n=3,#code-1,2 do
        local p=code:sub(1,n)
        prefixes[p]=math.max(prefixes[p] or 0, rows[1][2])
    end
end

-- Read each syllable as a compact string at module load. Lazy table parsing
-- would create thousands of Lua objects on a single keypress.
local shards={}
local guard5
local guard_size = math.ceil(26^5 / 8)
if io and ipc.get_data_dir then
    local file=io.open(ipc.get_data_dir().."/lexicon/zrm.idx","rb")
    if file then
        if file:read("*l")=="RimeFlow-2" then
            for _=1,676 do
                local header=file:read("*l")
                if not header then break end
                local id,n=header:match("^([a-z][a-z]) (%d+)$")
                n=tonumber(n)
                if not n or n<1 or n>4194304 then shards={}; break end
                local data=file:read(n)
                if not data or #data~=n then shards={}; break end
                shards[id]={data=data,entries={},count=0}
            end
        end
        file:close()
    end
    -- An older installation without a complete mask keeps the original thresholds.
    if next(shards) and keys.first_chars then
        local mask=io.open(ipc.get_data_dir().."/lexicon/guard5.bin","rb")
        if mask then
            local data=mask:read(guard_size+1)
            mask:close()
            if data and #data==guard_size then guard5=data end
        end
    end
end

-- The caller supplies canonical lowercase codes. Match the base-26 packing
-- in build_lexicon.py. No file access or dictionary iteration on a keypress.
function M.protected_prefix(code)
    if not guard5 or #code<5 then return false end
    local pos=0
    for i=1,5 do pos=pos*26+code:byte(i)-97 end
    local byte=guard5:byte(math.floor(pos/8)+1)
    return byte and math.floor(byte / 2^(pos%8))%2==1 or false
end

local function lookup(code)
    local shard=shards[code:sub(1,2)]
    if shard then
        local value=shard.entries[code]
        if value==nil then
            local _,pos=shard.data:find("\n"..code.."\t",1,true)
            value=false
            if pos then
                local line=shard.data:sub(pos+1,(shard.data:find("\n",pos+1,true) or 0)-1)
                value=tonumber(line)
                if not value then
                    local rows={}
                    for word,weight in line:gmatch("([^,:]+):(%d+)") do
                        rows[#rows+1]={word,tonumber(weight)}
                    end
                    value=rows[1] and rows or false
                end
            end
            if shard.count>=128 then shard.entries={}; shard.count=0 end
            shard.entries[code]=value
            shard.count=shard.count+1
        end
        if value then return value end
    end
    return seed[code] or prefixes[code]
end

function M.canonical(s)
    return (s:gsub("%a%a",keys.aliases))
end
function M.valid(code)
    if #code%2~=0 then return false end
    for i=1,#code,2 do
        local pair=code:sub(i,i+1)
        if not keys.syllables[keys.aliases[pair] or pair] then return false end
    end
    return true
end
function M.exact(code)
    local rows=lookup(code)
    if type(rows)=="table" then return rows end
end
function M.prefix(code)
    local weight=lookup(code)
    return type(weight)=="number" and weight or 0
end
return M
