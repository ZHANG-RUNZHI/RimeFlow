-- 短期上文仅留在本次输入会话，切换作用域或断句即失效。
local M = {}

function M.reset(scope)
    M.held = nil
    M.request, M.presentation = nil,nil
    M.scope = scope
    M.last_committed_word = ""
    M.recent_words = {}
    M.semantic_typo_offer = nil
    M.pending_correction = nil
end

-- Older installed filters may still query the removed post-undo lock.
function M.is_normal_4key_locked() return false end

function M.push_word(text)
    if text == "" then return end
    M.last_committed_word = text
    local words = M.recent_words
    words[#words + 1] = text
    if #words > 8 then table.remove(words,1) end
end

function M.backspace()
    local words = M.recent_words
    if #words == 0 then return end
    local tail = words[#words]:gsub("[^\128-\191][\128-\191]*$", "")
    if tail == "" then table.remove(words) else words[#words] = tail end
    M.last_committed_word = words[#words] or ""
end

function M.context_window()
    local words = M.recent_words
    return table.concat(words, "", math.max(1, #words - 5))
end

M.reset(nil)
return M
