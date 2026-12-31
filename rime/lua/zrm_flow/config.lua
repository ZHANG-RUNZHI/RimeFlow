-- zrm_flow/config.lua
-- 默认配置（自动由 %LOCALAPPDATA%\zrm-flow\policy_cache.lua 中的 settings 热覆盖）

local M = {
    enabled = true,

    -- 双拼节奏保护：仅启用 L4 四键直出 + L2 两键直出
    l4_auto_commit = true,
    l4_unique_auto_commit = true,
    l2_auto_commit = true,
    l68_auto_commit = true,
    auto_push_5th_key = true,
    single_push_enabled = true,
    pseudo_split_enabled = true,
    auto_commit_threshold = 0.90,
    auto_commit_typo = false,
    semantic_typo_enabled = true,
    local_ai_enabled = true,
    local_predict_l2 = true,
    local_predict_l4 = true,

    -- 零小指、零数字键（z/c/s 模糊音释放的声母位 v/i/u）
    page_size = 3,
    key_select_2 = "u",       -- 右手食指
    key_select_3 = "i",       -- 右手中指
    key_undo_page = "v",      -- 左手食指：翻页 / 撤回自动上屏并锁定本次纯正常 4 键

    undo_window_sec = 4.5,
    implicit_backspace_sec = 3.5,
    correction_pair_sec = 6.0,
    show_ai_badge = true,

    policy_reload_interval = 1.2,
    heartbeat_ttl_sec = 10.0,
}

function M.merged(policy)
    local out = {}
    for k, v in pairs(M) do
        if type(v) ~= "function" then
            out[k] = v
        end
    end
    if policy and type(policy.settings) == "table" then
        for k, v in pairs(policy.settings) do
            if out[k] ~= nil then
                out[k] = v
            end
        end
    end
    return out
end

return M
