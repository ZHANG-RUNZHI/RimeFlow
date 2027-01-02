-- 仅保留显式选词和后续编码键触发的顶功。旧版直出开关不会从缓存恢复。
local M = {
    enabled = true,
    auto_push_5th_key = true, -- 兼容旧策略里的顶功总开关
    semantic_typo_enabled = true,
    local_ai_enabled = true,
    local_predict_l2 = true,
    local_predict_l4 = true,
    show_ai_badge = true,
    page_size = 3,
    key_select_2 = "u",
    key_select_3 = "i",
    key_next_page = "Tab",
    key_prev_page = "v",
    correction_pair_sec = 6.0,
    policy_reload_interval = 1.2,
}

function M.merged(policy)
    local out = {}
    for k,v in pairs(M) do
        if type(v) ~= "function" then out[k] = v end
    end
    for k,v in pairs((policy and policy.settings) or {}) do
        if out[k] ~= nil and type(out[k]) == type(v) then out[k] = v end
    end
    return out
end

return M
