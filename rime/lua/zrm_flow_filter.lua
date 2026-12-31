-- zrm_flow_filter.lua
-- 本地实时 AI 前瞻提权 + 专业词 / 常用英文习惯置顶（无冗余［习惯］角标干扰）

local config = require("zrm_flow.config")
local ipc = require("zrm_flow.ipc")
local state = require("zrm_flow.state")

local M = {}
function M.init(env) end
function M.fini(env) end

function M.func(input, env)
    local raw_code = env.engine.context.input or ""
    if raw_code == "" then
        for cand in input:iter() do yield(cand) end
        return
    end
    local code = raw_code:lower()

    local policy = ipc.get_policy(config.policy_reload_interval)
    local cfg = config.merged(policy)
    if not cfg.enabled then
        for cand in input:iter() do yield(cand) end
        return
    end

    local target_word = nil
    local target_badge = nil

    -- 1. 双图谱（TF-IDF 主题图 + 真实连词序列图）+ 本地 AI 实时预测置顶（保证狂按空格 & 顶功永远首候选准确！）
    if cfg.local_ai_enabled and not state.is_normal_4key_locked() then
        local live = ipc.get_live_predictions()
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
    end

    -- 2. 上文高频尾单字规则置顶（即使关闭自动上屏，按空格也永远首位出对的字，如 输入+fa -> 法）
    if not target_word and #code == 2 and type(policy.l2_rules) == "table" then
        local prev = state.last_committed_word or ""
        if prev ~= "" and type(policy.l2_rules[prev .. "|" .. code]) == "table" then
            target_word = policy.l2_rules[prev .. "|" .. code].word
        end
    end

    -- 3. 个人显式置顶 / 专业词 / 常用英文习惯（静默提权，不贴多余角标）
    if not target_word and type(policy.pin_words) == "table" and policy.pin_words[code] then
        target_word = policy.pin_words[code]
    end

    if not target_word and type(policy.english_habits) == "table" and type(policy.english_habits[code]) == "table" then
        target_word = policy.english_habits[code].word
    end

    if not target_word and type(policy.l4_whitelist) == "table" and type(policy.l4_whitelist[code]) == "table" then
        target_word = policy.l4_whitelist[code].word
    end

    -- 4. 长期词频静默提权（仅对 >= 2 码词条生效且至少命中 2 次，绝不误锁单字母如 d->都，也不贴［习惯］）
    if not target_word and #code >= 2 and type(policy.word_stats) == "table" then
        local ws = policy.word_stats[code]
        if type(ws) == "table" and ws.word and (ws.commits or 0) >= 2 and (ws.confidence or 0) >= 0.80 then
            target_word = ws.word
        end
    end

    if not target_word then
        for cand in input:iter() do yield(cand) end
        return
    end

    local buf = {}
    local flushed = false
    local scanned = 0
    -- 必须直接使用 for cand in input:iter() do（不能把 input:iter() 存成单变量，否则会丢失 C++ Translation 状态参数）
    for cand in input:iter() do
        if flushed then
            yield(cand)
        else
            scanned = scanned + 1
            if cand.text == target_word then
                local promoted = cand
                if cfg.show_ai_badge and target_badge and (cand.comment == nil or cand.comment == "") then
                    promoted = Candidate(cand.type, cand.start, cand._end, cand.text, target_badge)
                    promoted.preedit = cand.preedit
                end
                yield(promoted)
                for i = 1, #buf do yield(buf[i]) end
                buf = {}
                flushed = true
            else
                buf[#buf + 1] = cand
                if scanned >= 15 then
                    for i = 1, #buf do yield(buf[i]) end
                    buf = {}
                    flushed = true
                end
            end
        end
    end

    if not flushed then
        for i = 1, #buf do yield(buf[i]) end
    end
end

return M
