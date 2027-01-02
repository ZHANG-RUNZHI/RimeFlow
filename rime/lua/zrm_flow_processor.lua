-- 流韵动态八码。只有显式选词或下一编码键可以提交，码满、模型返回均不提交。
local config = require("zrm_flow.config")
local ipc = require("zrm_flow.ipc")
local state = require("zrm_flow.state")
local has_decoder, decoder = pcall(require,"zrm_flow.decoder")
local M = {}
local ACCEPT, PASS = 1, 2
local punctuation = {
    comma="，", period="。", exclam="！", question="？", semicolon="；", colon="：",
    ["Shift+1"]="！", ["Shift+slash"]="？", ["Shift+semicolon"]="：",
}
local trailing_punct = {"，","。","！","？","；","：","、",",",".","!","?",";",":"}

-- Keep one-key characters separate from the speller's syllable algebra. A
-- one-key segment inside a longer composition must not become a short phrase.
local shortcuts = {a="啊", b="不", c="从", d="的", e="额", f="发", g="个", h="好",
    j="就", k="看", l="了", m="没", n="你", o="哦", p="平", q="去", r="人",
    s="是", t="他", w="我", x="想", y="一", z="在"}
M.shortcut = {}
function M.shortcut.func(input,seg,env)
    if not shortcuts[input] or seg.start~=0 or seg._end~=1
        or env.engine.context.input~=input then return end
    local cand=Candidate("zrm_shortcut",0,1,shortcuts[input],"")
    cand.quality=110
    yield(cand)
end

-- Older deployments may not have a separate lexicon decoder. Only trust
-- visible, exact candidates here. Never invent a completion from a prefix.
local function fallback(env,seg,raw,head,policy,nextkey)
    local n = head._end
    if not utf8 or n < 2 or n % 2 ~= 0 or n > #raw or utf8.len(head.text)*2 ~= n then return end
    if (policy.blacklist or {})[raw] then return end
    if #raw < 8 and (policy.l68_prefixes or {})[raw] then return end
    if #raw == 2 then
        env.first_syllable = {code=raw,text=head.text}
        -- Only explicit user opt-ins can resolve an isolated syllable this early.
        local rule=(policy.single_push_map or {})[raw]
        local prefix=raw..nextkey
        if not rule or rule.source~="user" or rule.word~=head.text
            or (policy.single_push_exemptions or {})[prefix] then return end
    elseif #raw == 4 then
        -- Keep competing full words and possible single-character boundaries
        -- visible for the next syllable. The next key is never discarded.
        env.contested = nil
        if head.type=="sentence" or n~=4 then return end
        if raw:sub(3)=="yi" or raw:sub(1,2)=="de" then
            env.contested=raw
            return
        end
        seg.menu:prepare(3)
        for i=1,math.min(seg.menu:candidate_count(),3)-1 do
            local rival=seg.menu:get_candidate_at(i)
            if rival._end==4 and rival.type~="sentence" and rival.type~="zrm_sem_typo"
                and rival.type~="ai_typo" and utf8.len(rival.text)==2 and rival.text~=head.text
                and (head.quality or 0)-(rival.quality or 0)<1 then
                env.contested=raw
                return
            end
        end
    elseif #raw == 6 then
        -- A sentence whose first syllable is still the same standalone
        -- character may release that character and retain the full next word.
        if n ~= 6 then return end
        if head.type=="sentence" then
            local first=env.first_syllable
            if first and raw:sub(1,2)==first.code and head.text:sub(1,#first.text)==first.text
                and (first.text=="的" or first.text=="了" or head.text:sub(#first.text+1,#first.text+3)=="一") then
                return 2,first.text
            end
            return
        end
        if raw:sub(1,4)==env.contested then return end
    end
    return n,head.text
end

local function sync_scope(env)
    local s = ipc.get_scope and ipc.get_scope() or env.scope_token
    if state.scope ~= s then state.reset(s) end
    if env.scope ~= s then
        env.scope, env.last, env.pending, env.raw = s, nil, nil, ""
        env.erasing=nil
        env.first_syllable, env.contested = nil,nil
    end
end

local function chinese(text)
    if not text or text == "" then return false end
    if not utf8 then return text:find("[\228-\233]") ~= nil end
    for _,c in utf8.codes(text) do
        if not ((c >= 0x3400 and c <= 0x9fff) or (c >= 0x20000 and c <= 0x323af)
            or (c >= 0xf900 and c <= 0xfaff) or c == 0x3007) then return false end
    end
    return true
end

local function active(ctx)
    local comp = ctx.composition
    if not comp or comp:empty() then return end
    local seg = comp:back()
    if seg and seg.menu then return seg end
end

-- Build once per policy revision. A known English continuation must not be
-- swallowed as a Chinese shortcut or split into words while the user types.
local indexed_habits, english_prefixes
local function english_continuation(policy, raw, key)
    local habits=policy.english_habits
    if type(habits)~="table" then return false end
    if indexed_habits~=habits then
        indexed_habits,english_prefixes=habits,{}
        for code in pairs(habits) do
            if type(code)=="string" then
                for n=3,math.min(24,#code) do english_prefixes[code:sub(1,n):lower()]=true end
            end
        end
    end
    return english_prefixes[raw..key]
end

local function emit(ev)
    -- Failure to save a learning event must never consume or duplicate a key.
    if ipc.invalidate_predictions then ipc.invalidate_predictions() end
    state.request=nil
    ev.scope = state.scope
    local ok = pcall(ipc.append_event,ev)
    if not ok and log and log.error then log.error("RimeFlow event unavailable") end
end

local function at(seg, i)
    if not seg or i < 0 then return end
    local menu = seg.menu
    menu:prepare(i + 1)
    if i < menu:candidate_count() then return menu:get_candidate_at(i) end
end

-- Capture plain values before selecting or clearing. A Rime segment does not survive either.
-- Count only a correction actually present on the inspected page.
-- These observations have no text or raw code, and must not cancel prefetch.
local function count_signal(kind,swap)
    if not ipc.nonce or not state.scope or state.scope=="" then return end
    pcall(ipc.append_event,{type="flow_signal",scope=state.scope,action=kind,swap=swap or nil})
end

local function observe_offer(seg,raw,size)
    local offer=state.semantic_typo_offer
    if not offer or offer.seen or not seg or raw~=offer.code then return end
    local start=math.floor((seg.selected_index or 0)/size)*size
    for i=start,start+size-1 do
        local row=at(seg,i)
        if row and row.type=="zrm_sem_typo" and row.text==offer.word then
            offer.seen=true
            count_signal("offer",offer.swap)
            return
        end
    end
end

local function snapshot(seg, raw, idx, key, size)
    local rows, c = {}, at(seg, idx)
    local limit = math.min(60, (math.floor(idx/size)+1)*size)
    if seg then
        seg.menu:prepare(limit)
        for i=0, math.min(limit, seg.menu:candidate_count())-1 do
            rows[i+1] = seg.menu:get_candidate_at(i).text
        end
    end
    observe_offer(seg,raw,size)
    local offer = state.semantic_typo_offer
    local correction = c and offer and offer.code == raw:sub(1,c._end) and c.text == offer.word and c.type=="zrm_sem_typo"
    return {
        input_before=raw, key=key, idx=c and idx or -1, size=size,
        presentation=state.presentation and state.presentation.raw==raw and state.presentation or nil,
        text=c and c.text or "", start=c and c.start or 0, stop=c and c._end or 0,
        typo=correction or (c and (c.type=="zrm_sem_typo" or c.type=="ai_typo")),
        correct_code=correction and offer.correct_code or nil, rows=rows,
    }
end

local function record(env, info, code, text, kind)
    if code == "" or text == "" then return end
    if not chinese(text) and not (#text >= 2 and #text <= 24 and text:match("^[a-zA-Z][a-zA-Z0-9_%-]*$")) then
        return
    end
    local ev = {
        type=kind, code=code, raw_code=code, input_before=info.input_before,
        committed=text, selected_index=info.idx, selected_key=info.key,
        candidates=info.rows, context_before=state.last_committed_word,
        page_size=info.size, presentation=info.presentation,
        choice_id=ipc.nonce and ipc.nonce() or nil,
        context_window=state.context_window(),
    }
    if info.correct_code and info.correct_code ~= "" and text == info.text and kind ~= "auto_push" then
        ev.type, ev.wrong_code, ev.correct_code = "semantic_typo_pick", code, info.correct_code
    end
    local old = state.pending_correction
    if not ev.choice_id and old and old.deleted and kind ~= "auto_push" and os.clock()-old.clock <= config.correction_pair_sec
        and old.word ~= text and not info.typo then
        emit({type="correction_pair", wrong_code=old.code, wrong_word=old.word,
            right_code=code, right_word=text, context_before=old.before, context_window=ev.context_window})
    end
    emit(ev)
    state.semantic_typo_offer, state.pending_correction = nil, nil
    state.push_word(text)
    env.last = {code=code, word=text, left=utf8 and utf8.len(text) or #text, clock=os.clock(),
        before=ev.context_before, idx=info.idx, rows=info.rows}
end

local function boundary(env, ch)
    local last=env.last
    emit({type="sentence_boundary", char=ch, context_before=state.last_committed_word,
        context_window=state.context_window(), raw_code=last and last.code or "",
        selected_index=last and last.idx or -1, candidates=last and last.rows})
    env.last, state.pending_correction = nil, nil
    if ch=="，" or ch=="、" or ch=="：" or ch=="," or ch==":" then
        state.push_word(ch)
    else
        state.reset(state.scope)
    end
end

local function erase(env)
    local last = env.last
    emit({type="raw_backspace", count=1, context_before=state.last_committed_word,
        context_window=state.context_window(), raw_code=last and last.code or "",
        selected_index=last and last.idx or -1, candidates=last and last.rows})
    state.backspace()
    state.pending_correction = nil
    if not last or os.clock()-last.clock > config.correction_pair_sec then
        env.last = nil
        return
    end
    last.left = last.left - 1
    if last.left == 0 then
        last.deleted, last.clock = true, os.clock()
        state.pending_correction, env.last = last, nil
    end
end

local function committed(env, c)
    if env.managed or c:get_option("ascii_mode") then return end
    local old_scope = env.scope
    sync_scope(env)
    if old_scope ~= env.scope or not config.merged(ipc.get_policy(config.policy_reload_interval)).enabled then return end
    local info = env.pending
    env.pending = nil
    local text = c:get_commit_text() or ""
    local code = info and info.input_before or c.input or ""
    if code == "" then code = env.raw or "" end
    env.raw = ""
    if code == "" or not code:match("^[a-z]+$") or text == "" then return end
    if not info then
        local seg = active(c)
        info = snapshot(seg, code, seg and seg.selected_index or 0, "native", env.engine.schema.page_size or 3)
    end
    local ch = info.punct
    for _,suffix in ipairs(trailing_punct) do
        if text:sub(-#suffix) == suffix then
            text, ch = text:sub(1,-#suffix-1), ch or suffix
            break
        end
    end
    if info.text ~= text then info.idx = -1 end
    record(env, info, code, text, "manual_commit")
    if ch then boundary(env, ch) end
end

function M.init(env)
    local ctx = env.engine.context
    env.scope_token = {}
    sync_scope(env)
    env.commit_conn = ctx.commit_notifier:connect(function(c) committed(env,c) end)
    if ctx.update_notifier then
        env.input_conn = ctx.update_notifier:connect(function(c)
            -- The speller appends the last letter after the processor runs.
            env.raw = c.input or ""
            if env.raw == "" then
                env.pending=nil
                state.request,state.presentation=nil,nil
            end
            if state.held then
                if #env.raw<=8 or env.raw:sub(1,8)~=state.held.raw then
                    state.held=nil
                else
                    local seg=active(c)
                    if seg then seg.prompt="  请选择 · "..env.raw:sub(9) end
                end
            end
        end)
    end
end

function M.fini(env)
    if env.commit_conn then env.commit_conn:disconnect() end
    if env.input_conn then env.input_conn:disconnect() end
end

local function page(ctx, seg, size, dir)
    local target = (math.floor(seg.selected_index / size) + dir) * size
    if target < 0 or not at(seg, target) then return ACCEPT end
    if not ctx.highlight or ctx:highlight(target) == false then seg.selected_index = target end
    return ACCEPT
end

local function replace(env, info, n, text, kind, nextkey)
    local ctx, raw = env.engine.context, info.input_before
    -- Partial picks commit exactly their covered span. Preserve every remaining key.
    local tail = raw:sub(n+1) .. (nextkey or "")
    env.managed = true
    if n == #raw and info.text == text and info.stop == n and info.idx >= 0 then
        local ok = ctx:select(info.idx)
        if ok == false then env.managed = false; return PASS end
        if ctx:is_composing() then ctx:commit() end
    else
        env.engine:commit_text(text)
        ctx:clear()
    end
    env.managed, env.pending = false, nil
    env.first_syllable, env.contested = nil,nil
    record(env, info, raw:sub(1,n), text, kind)
    if tail ~= "" then
        ctx:push_input(tail)
        if ctx.input ~= tail then ctx.input = tail end
    end
    env.raw = tail
    return ACCEPT
end

-- Keep queued keystrokes inside Rime input, not in an invisible private
-- buffer. Backspace, Escape, caret edits and the next selection then retain
-- their ordinary semantics. Only the first 8 letters participate in scoring.
local function hold_menu(seg,raw,idx,size)
    local rows={}
    seg.menu:prepare(math.max(idx+size,12))
    for i=0,math.min(seg.menu:candidate_count(),math.max(idx+size,12))-1 do
        local c=seg.menu:get_candidate_at(i)
        rows[i+1]={text=c.text,stop=c._end,kind=c.type,comment=c.comment or ""}
    end
    state.held={raw=raw,rows=rows,scope=state.scope,idx=idx}
end

local function dispatch(key, env)
    if key:release() or key:ctrl() or key:alt() or key:super() then return PASS end
    local keyname = key:repr()
    local ctx = env.engine.context
    if ctx:get_option("ascii_mode") then return PASS end
    local ch = punctuation[keyname]
    local alpha = keyname:match("^[a-z]$")
    local number = keyname:match("^[1-9]$")
    local page_key=keyname=="minus" or keyname=="equal"
    local move=keyname=="Left" or keyname=="Right" or keyname=="Home" or keyname=="End"
        or keyname=="Delete" or keyname=="Up" or keyname=="Down"
    if not (alpha or number or ch or move or page_key or keyname=="Tab" or keyname=="BackSpace"
        or keyname=="Return" or keyname=="space") then return PASS end
    sync_scope(env)
    local policy = ipc.get_policy(config.policy_reload_interval)
    local cfg = config.merged(policy)
    if not cfg.enabled then return PASS end
    local raw = ctx.input or ""
    if env.erasing then
        if alpha and os.time()-env.erasing<=6 then count_signal("retype") end
        if keyname~="BackSpace" then env.erasing=nil end
    end
    env.pending, env.raw = nil, raw
    if raw == "" then
        env.first_syllable, env.contested = nil,nil
        if move then
            emit({type="position_unknown"})
            env.last=nil
            state.reset(state.scope)
        elseif keyname == "Return" then boundary(env, "\n")
        elseif ch then boundary(env, ch)
        elseif keyname == "BackSpace" then erase(env) end
        return PASS
    end
    if state.held and (#raw<=8 or raw:sub(1,8)~=state.held.raw) then state.held=nil end
    if not raw:match("^[a-z]+$") then return PASS end
    local seg = active(ctx)
    local size = env.engine.schema.page_size or cfg.page_size
    observe_offer(seg,raw,size)
    if keyname=="BackSpace" then
        if (ctx.caret_pos or #raw)>0 then
            env.erasing=os.time()
            count_signal("erase_code")
        end
        return PASS
    end
    local idx = seg and seg.selected_index or 0
    local cand = at(seg, idx)
    if keyname == "Return" or ch then
        env.pending = snapshot(seg, raw, idx, keyname, size)
        env.pending.punct = ch
        return PASS
    end
    if not cand then return PASS end
    -- A later page can start with an emoji or English translation. Navigation
    -- belongs to the menu and must not depend on the highlighted text.
    if keyname == cfg.key_next_page or keyname=="equal" then return page(ctx, seg, size, 1) end
    if keyname=="minus" or (keyname==cfg.key_prev_page and idx>=size) then
        return page(ctx, seg, size, -1)
    end
    if not chinese(cand.text) then return PASS end
    if (ctx.caret_pos and ctx.caret_pos ~= #raw) or (seg.start or 0) ~= 0 then return PASS end
    local even = #raw % 2 == 0
    -- On page one an odd-length prefix still needs its final, as in hv or qv.
    if even and keyname == cfg.key_prev_page then return ACCEPT end
    local offset
    if even and keyname == cfg.key_select_2 then offset=1
    elseif even and keyname == cfg.key_select_3 then offset=2
    elseif number and tonumber(number) <= size then offset=tonumber(number)-1 end
    if offset or keyname=="space" then
        local target = offset and (math.floor(idx/size)*size+offset) or idx
        local info = snapshot(seg, raw, target, keyname, size)
        if info.idx < 0 or info.start ~= 0 or info.stop <= 0 or info.stop > #raw then return PASS end
        local kind = (keyname=="space" or number) and "manual_commit" or "manual_select"
        return replace(env,info,info.stop,info.text,kind)
    end
    if not even or not alpha or #raw > 8 or not cfg.auto_push_5th_key then return PASS end
    if keyname=="u" or keyname=="i" or keyname=="v" then return PASS end
    if english_continuation(policy,raw,keyname) then return PASS end
    local info = snapshot(seg, raw, idx, keyname, size)
    if info.start ~= 0 then return PASS end
    if info.typo then
        if #raw==8 then hold_menu(seg,raw,idx,size) end
        return PASS
    end
    local full = info.stop == #raw and info.text or ""
    local live = ipc.get_live_predictions(state.scope)
    local n,text
    if has_decoder then
        n,text = decoder.push(raw,keyname,full,policy,live,cand.type)
    else
        n,text = fallback(env,seg,raw,cand,policy,keyname)
    end
    if type(n) ~= "number" or n < 2 or n > #raw or n%2 ~= 0 or not chinese(text) then
        if #raw==8 then hold_menu(seg,raw,idx,size) end
        return PASS
    end
    -- Never substitute a different full-span result for an explicitly highlighted item.
    if n == #raw and (full=="" or text~=full) then return PASS end
    if idx > 0 and (n ~= #raw or text ~= full) then return PASS end
    if info.stop ~= n or info.text ~= text then
        info.idx = -1
        for i=1,#info.rows do
            local other = at(seg,i-1)
            if other.text == text and other._end == n then
                if other.type=="zrm_sem_typo" or other.type=="ai_typo" then return PASS end
                info.idx = i-1
                break
            end
        end
    end
    local offer=state.semantic_typo_offer
    if idx==0 and offer and offer.code==raw and not offer.weak then
        -- Only a push that passed all normal guards counts as blocked.
        if offer.seen then count_signal("blocked",offer.swap) end
        if #raw==8 then hold_menu(seg,raw,idx,size) end
        return PASS
    end
    return replace(env,info,n,text,"auto_push",keyname)
end

function M.func(key,env)
    local ok,value = pcall(dispatch,key,env)
    if not ok then
        env.managed,env.pending=false,nil
        if log and log.error then log.error("RimeFlow processor: "..tostring(value)) end
        return PASS
    end
    return value
end

return M
