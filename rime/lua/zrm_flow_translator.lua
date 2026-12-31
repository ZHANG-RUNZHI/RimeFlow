-- zrm_flow_translator.lua
-- 个人手误纠错 + 专业术语记忆 + 习惯英文词注入

local config = require("zrm_flow.config")
local ipc = require("zrm_flow.ipc")

local M = {}
function M.init(env) end
function M.fini(env) end

function M.func(input, seg, env)
    if not input or #input < 2 or #input > 24 then
        return
    end
    local policy = ipc.get_policy(config.policy_reload_interval)
    local cfg = config.merged(policy)
    if not cfg.enabled then
        return
    end

    local low = input:lower()

    -- 1. 常用英文习惯词注入（覆盖 melt_eng 缺词如 qwen/vram/deepseek 及个人大小写偏好如 AI/GPU/API）
    if type(policy.english_habits) == "table" then
        local eh = policy.english_habits[low]
        if type(eh) == "table" and eh.word and eh.word ~= "" then
            local cand = Candidate("en_habit", seg.start, seg._end, eh.word, "")
            cand.quality = 105
            yield(cand)
        end
    end

    if #input > 4 then
        return
    end

    -- 2. 专业术语 / 个人造词记忆注入（大词库缺词或低权词也能秒出）
    if type(policy.domain_terms) == "table" then
        local dt = policy.domain_terms[low]
        if type(dt) == "table" and dt.word and dt.word ~= "" then
            local cmt = cfg.show_ai_badge and "专业" or ""
            local cand = Candidate("domain_term", seg.start, seg._end, dt.word, cmt)
            cand.quality = 110
            yield(cand)
        end
    end

    -- 3. 个人手滑错码纠错注入
    if type(policy.typo_map) == "table" then
        local entry = policy.typo_map[low]
        if type(entry) == "table" and entry.word and entry.word ~= "" then
            local cmt = cfg.show_ai_badge and ("纠错→" .. (entry.correct_code or "")) or ""
            local cand = Candidate("ai_typo", seg.start, seg._end, entry.word, cmt)
            cand.quality = 100
            yield(cand)
        end
    end
end

return M
