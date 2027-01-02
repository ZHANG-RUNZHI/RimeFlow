-- Supply complete spans only. The filter keeps any proposed repair behind
-- the original reading. Never rewrite the input to the proposed code.
local config = require("zrm_flow.config")
local ipc = require("zrm_flow.ipc")
local state = require("zrm_flow.state")
local lex = require("zrm_flow.lexicon")
local decoder = require("zrm_flow.decoder")
local M = {}

function M.func(input,seg,env)
    local held=state.held
    if held and held.scope==state.scope and #input>8 and input:sub(1,8)==held.raw and seg.start==0 then
        -- Ensure a menu exists even if the extra raw keys have no spelling.
        local row=held.rows[1]
        if row then yield(Candidate(row.kind,0,row.stop,row.text,row.comment)) end
        return
    end
    if not input or #input<2 or #input>24 or seg.start~=0 or seg._end~=#input
        or env.engine.context.input~=input then return end
    local policy=ipc.get_policy(config.policy_reload_interval)
    local cfg=config.merged(policy)
    if not cfg.enabled then return end
    local raw=input:lower()
    local code=lex.canonical(raw)
    local function emit(kind,word,label,quality)
        if word and word~="" then
            local c=Candidate(kind,0,#input,word,cfg.show_ai_badge and label or "")
            c.quality=quality
            yield(c)
        end
    end
    local habit=(policy.english_habits or {})[raw]
    if habit then emit("en_habit",habit.word,"",105) end
    if #raw%2~=0 or #raw>8 or not raw:match("^[a-z]+$") then return end
    if (policy.blacklist or {})[code] then return end
    local fixed=(policy.domain_terms or {})[code] or (policy.l68_rules or {})[code]
    if fixed then emit("domain_term",fixed.word,"专业",100) end
    if #raw<4 then return end
    local live=ipc.get_live_predictions(state.scope)
    local hint=decoder.target(code,policy,live,state.last_committed_word)
    local rows=lex.exact(code)
    if rows then
        for i,row in ipairs(rows) do
            -- A complete long word competes against a composed sentence.
            -- On 4 keys leave the engine's native phrase ordering in charge.
            if #raw>=6 or hint==row[1] then
                emit("zrm_phrase",row[1],"",#raw>=6 and (20-i) or -20)
            end
        end
    end
    local offer=decoder.correction(raw,policy,live)
    if offer then
        state.semantic_typo_offer=offer
        emit("zrm_sem_typo",offer.word,"纠",-100)
    end
end
return M
