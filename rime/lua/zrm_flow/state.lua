-- zrm_flow/state.lua
-- 跨组件共享运行时状态（含「v 撤回后锁定本次纯正常 4 键模式」机制）

local M = {
    last_committed_word = "",
    recent_words = {},
    last_auto_commit = nil,

    -- 按 v 撤回后开启：本词期间彻底关闭 L2/L4 提前猜词，确保按正常 4 键大词库输入
    normal_4key_lock = false,
    normal_4key_lock_clock = 0,

    pending_correction = nil,
    last_normal_commit = nil,
    last_single_push = nil,
    session_exempt_p3 = {},
    semantic_typo_offer = nil,
    in_managed_commit = false,
    last_input_seen = "",
    seq = 0,
}

function M.next_event_id()
    M.seq = M.seq + 1
    return string.format("fl_%d_%d", os.time(), M.seq)
end

function M.is_normal_4key_locked()
    if not M.normal_4key_lock then
        return false
    end
    if (os.clock() - M.normal_4key_lock_clock) > 15.0 then
        M.normal_4key_lock = false
        return false
    end
    return true
end

function M.activate_normal_4key_lock()
    M.normal_4key_lock = true
    M.normal_4key_lock_clock = os.clock()
end

function M.release_normal_4key_lock()
    M.normal_4key_lock = false
end

function M.push_word(word)
    if not word or word == "" then
        return
    end
    M.last_committed_word = word
    table.insert(M.recent_words, word)
    if #M.recent_words > 8 then
        table.remove(M.recent_words, 1)
    end
end

function M.context_window()
    local n = #M.recent_words
    if n == 0 then
        return ""
    end
    local s = math.max(1, n - 5)
    local parts = {}
    for i = s, n do
        parts[#parts + 1] = M.recent_words[i]
    end
    return table.concat(parts, "")
end

return M
