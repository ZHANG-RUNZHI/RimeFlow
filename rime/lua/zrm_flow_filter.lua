-- zrm_flow_filter.lua
-- 本地实时预测置顶 + 专业词/常用英文习惯提权 + 语义双拼纠错（固定插入第 2 候选位 u 键，不抢首位）

local config = require("zrm_flow.config")
local ipc = require("zrm_flow.ipc")
local state = require("zrm_flow.state")

local QWERTY_ADJ = {
    q = "was", w = "qeasd", e = "wrsdf", r = "etdfg", t = "ryfgh",
    y = "tughj", u = "yihjk", i = "uojkl", o = "ipkl", p = "ol",
    a = "qwszx", s = "qweadzxc", d = "wersfxcv", f = "ertdgcvb", g = "rtyfhvbn",
    h = "tyugjbnm", j = "yuihknm", k = "uiojlm", l = "iopk",
    z = "asx", x = "zsdc", c = "xdfv", v = "cfgb", b = "vghn", n = "bhjm", m = "njk",
}

-- 自然码前后鼻音韵母易混对（仅在偶数码韵母位 2 / 4 生效：en/eng, an/ang, in/ing, ian/iang, uan/uang, un/ong）
local ZRM_NASAL_FINAL = {
    f = "g", g = "f",
    j = "h", h = "j",
    b = "y", y = "bs", s = "y",
    m = "d", r = "d", d = "mr",
}

local function utf8_len(s)
    if not s then return 0 end
    local _, n = s:gsub("[^\128-\191]", "")
    return n
end

local function is_qwerty_adj(a, b)
    local row = QWERTY_ADJ[a]
    return row ~= nil and row:find(b, 1, true) ~= nil
end

local function is_zrm_nasal_final(a, b)
    local row = ZRM_NASAL_FINAL[a]
    return row ~= nil and row:find(b, 1, true) ~= nil
end

local function match_typo_4(typed, target, key_confusions)
    if type(target) ~= "string" or #target ~= 4 or typed == target then
        return false, 0, nil
    end
    local d1, d2, cnt = 0, 0, 0
    for i = 1, 4 do
        if typed:byte(i) ~= target:byte(i) then
            cnt = cnt + 1
            if cnt == 1 then
                d1 = i
            elseif cnt == 2 then
                d2 = i
            else
                return false, 0, nil
            end
        end
    end
    if cnt == 1 then
        local wc = typed:sub(d1, d1)
        local rc = target:sub(d1, d1)
        local role = (d1 % 2 == 1) and "initial" or "final"
        if type(key_confusions) == "table" and key_confusions[role .. ":" .. wc .. ">" .. rc] then
            return true, 2.0, "personal_key"
        end
        if is_qwerty_adj(wc, rc) then
            return true, 1.0, "qwerty_adj"
        end
        if role == "final" and is_zrm_nasal_final(wc, rc) then
            return true, 0.95, "zrm_nasal"
        end
        return false, 0, nil
    elseif cnt == 2 and d2 == d1 + 1 then
        if typed:byte(d1) == target:byte(d2) and typed:byte(d2) == target:byte(d1) then
            return true, 1.25, "transpose"
        end
    end
    return false, 0, nil
end

local function find_semantic_typo(code, policy, live)
    if #code ~= 4 then
        return nil, nil, false, false
    end
    -- 0. 已学成的精确错码映射直接进入第 2 位兜底
    if type(policy.typo_map) == "table" and type(policy.typo_map[code]) == "table" then
        local t = policy.typo_map[code]
        if t.word and t.word ~= "" and (not t.auto_commit) then
            return t.word, t.correct_code or "", true, true
        end
    end

    local key_conf = (type(policy.key_confusions) == "table") and policy.key_confusions or nil
    local best_word, best_code, best_score = nil, nil, 0
    local best_from_live, best_personal_key = false, false

    local function consider(tcode, word, conf, base_mult, from_live)
        if type(word) ~= "string" or word == "" or utf8_len(word) ~= 2 then
            return
        end
        local ok, dist_mult, kind = match_typo_4(code, tcode, key_conf)
        if not ok then
            return
        end
        local sc = (conf or 0.78) * dist_mult * base_mult
        if sc > best_score then
            best_score = sc
            best_word = word
            best_code = tcode
            best_from_live = from_live
            best_personal_key = (kind == "personal_key")
        end
    end

    -- 1. 实时语义预测候选（知识图谱 + 本地模型 Top-K）
    if live and type(live.l4_by_code) == "table" then
        for tcode, info in pairs(live.l4_by_code) do
            if type(info) == "table" and (info.confidence or 0) >= 0.55 then
                consider(tcode, info.word, info.confidence, 1.4, true)
            end
        end
    end

    -- 2. 个人高频词库兜底（常用词 / 专业词 / 词频 >= 2）
    if type(policy.l4_whitelist) == "table" then
        for tcode, info in pairs(policy.l4_whitelist) do
            if type(info) == "table" then
                consider(tcode, info.word, info.confidence or 0.90, 0.95, false)
            end
        end
    end
    if type(policy.domain_terms) == "table" then
        for tcode, info in pairs(policy.domain_terms) do
            if type(info) == "table" then
                consider(tcode, info.word, info.confidence or 0.90, 0.95, false)
            end
        end
    end
    if type(policy.word_stats) == "table" then
        for tcode, info in pairs(policy.word_stats) do
            if type(info) == "table" and (info.commits or 0) >= 2 and (info.confidence or 0) >= 0.65 then
                consider(tcode, info.word, info.confidence, 0.90, false)
            end
        end
    end

    return best_word, best_code, best_from_live, best_personal_key
end

local M = {}
function M.init(env) end
function M.fini(env) end

function M.func(input, env)
    local raw_code = env.engine.context.input or ""
    if raw_code == "" then
        state.semantic_typo_offer = nil
        for cand in input:iter() do yield(cand) end
        return
    end
    local code = raw_code:lower()

    local policy = ipc.get_policy(config.policy_reload_interval)
    local cfg = config.merged(policy)
    if not cfg.enabled then
        state.semantic_typo_offer = nil
        for cand in input:iter() do yield(cand) end
        return
    end

    local live = nil
    if cfg.local_ai_enabled and not state.is_normal_4key_locked() then
        live = ipc.get_live_predictions()
    end

    local target_word = nil
    local target_badge = nil

    -- 1. 实时预测置顶
    if live then
        if #code == 4 and type(live.l4_by_code) == "table" and type(live.l4_by_code[code]) == "table" then
            target_word = live.l4_by_code[code].word
            target_badge = "预测"
        elseif #code == 2 and type(live.l2_by_code) == "table" and type(live.l2_by_code[code]) == "table" then
            target_word = live.l2_by_code[code].word
            target_badge = "预测"
        elseif type(live.en_by_code) == "table" and type(live.en_by_code[code]) == "table" then
            target_word = live.en_by_code[code].word
            target_badge = "预测"
        end
    end

    -- 2. 上文高频尾单字规则置顶 & 三四字固定词置顶
    if not target_word and #code == 2 and type(policy.l2_rules) == "table" then
        local prev = state.last_committed_word or ""
        if prev ~= "" and type(policy.l2_rules[prev .. "|" .. code]) == "table" then
            target_word = policy.l2_rules[prev .. "|" .. code].word
        end
    end
    if not target_word and (#code == 6 or #code == 8) and type(policy.l68_rules) == "table" and type(policy.l68_rules[code]) == "table" then
        target_word = policy.l68_rules[code].word
    end

    -- 3. 个人显式置顶 / 专业词 / 常用英文习惯
    if not target_word and type(policy.pin_words) == "table" and policy.pin_words[code] then
        target_word = policy.pin_words[code]
    end
    if not target_word and type(policy.english_habits) == "table" and type(policy.english_habits[code]) == "table" then
        target_word = policy.english_habits[code].word
    end
    if not target_word and type(policy.l4_whitelist) == "table" and type(policy.l4_whitelist[code]) == "table" then
        target_word = policy.l4_whitelist[code].word
    end

    -- 4. 长期词频静默提权（仅 >= 2 码且至少命中 2 次）
    if not target_word and #code >= 2 and type(policy.word_stats) == "table" then
        local ws = policy.word_stats[code]
        if type(ws) == "table" and ws.word and (ws.commits or 0) >= 2 and (ws.confidence or 0) >= 0.80 then
            target_word = ws.word
        end
    end

    -- 5. 语义双拼纠错候选（仅 4 码，插在首位下方第 2 位 u 键，绝不抢占首位）
    local sem_word, sem_code, sem_from_live, sem_personal_key = nil, nil, false, false
    if #code == 4 and cfg.semantic_typo_enabled and not state.is_normal_4key_locked() then
        sem_word, sem_code, sem_from_live, sem_personal_key = find_semantic_typo(code, policy, live)
    end
    state.semantic_typo_offer = nil

    if not target_word and not sem_word then
        for cand in input:iter() do yield(cand) end
        return
    end

    local injected_sem = nil
    local yielded_first = false

    local function emit_ordered(cand)
        if not yielded_first then
            yielded_first = true
            yield(cand)
            if sem_word and sem_word ~= cand.text then
                local first_is_full_2char = (utf8_len(cand.text) == 2) and ((cand._end - cand.start) == #code)
                local first_ws = type(policy.word_stats) == "table" and policy.word_stats[code] or nil
                local first_familiar = (type(first_ws) == "table" and first_ws.word == cand.text and (first_ws.commits or 0) >= 2)
                    or (type(policy.l4_whitelist) == "table" and type(policy.l4_whitelist[code]) == "table" and policy.l4_whitelist[code].word == cand.text)
                    or (type(policy.domain_terms) == "table" and type(policy.domain_terms[code]) == "table" and policy.domain_terms[code].word == cand.text)
                if sem_from_live or sem_personal_key or (not first_is_full_2char) or (not first_familiar) then
                    state.semantic_typo_offer = {
                        code = code,
                        word = sem_word,
                        correct_code = sem_code or "",
                    }
                    local badge = cfg.show_ai_badge and "纠" or ""
                    local tc = Candidate("zrm_sem_typo", cand.start, cand._end, sem_word, badge)
                    tc.preedit = cand.preedit
                    yield(tc)
                    injected_sem = sem_word
                end
            end
        else
            if injected_sem and cand.text == injected_sem then
                return
            end
            yield(cand)
        end
    end

    if not target_word then
        for cand in input:iter() do
            emit_ordered(cand)
        end
        return
    end

    local buf = {}
    local flushed = false
    local scanned = 0
    -- 必须直接使用 for cand in input:iter() do（不能把 input:iter() 存成单变量）
    for cand in input:iter() do
        if flushed then
            emit_ordered(cand)
        else
            scanned = scanned + 1
            if cand.text == target_word then
                local promoted = cand
                if cfg.show_ai_badge and target_badge and (cand.comment == nil or cand.comment == "") then
                    promoted = Candidate(cand.type, cand.start, cand._end, cand.text, target_badge)
                    promoted.preedit = cand.preedit
                end
                emit_ordered(promoted)
                for i = 1, #buf do emit_ordered(buf[i]) end
                buf = {}
                flushed = true
            else
                buf[#buf + 1] = cand
                if scanned >= 15 then
                    for i = 1, #buf do emit_ordered(buf[i]) end
                    buf = {}
                    flushed = true
                end
            end
        end
    end

    if not flushed then
        for i = 1, #buf do emit_ordered(buf[i]) end
    end
end

return M
