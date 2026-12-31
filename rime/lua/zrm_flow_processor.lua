-- zrm_flow_processor.lua
-- 自然码三模糊音（z=zh, c=ch, s=sh）双拼节奏保护处理器：
-- 1. 保留 L2（两键直出）+ L4（四键直出）+ 第 5 键顶功，完美贴合双拼「两键一拍」节奏
-- 2. 零小指、零数字键：偶数码长位 u=第2选（右食指）、i=第3选（右中指）、v=翻页（左食指）
-- 3. 固定撤回键 v（自动上屏后）：
--    - 毫秒级撤回误上屏词，把刚敲过的前缀（如 L2 的 ni 或 L4 的 wock）原样放回编码框
--    - 同时锁定本次为「纯正常 4 键大词库模式」，绝不再提前猜词，直到本词打完自动解锁
--    - 后台同步将碰撞的 L2 规则自动降级为 L4，越用越稳！

local config = require("zrm_flow.config")
local ipc = require("zrm_flow.ipc")
local state = require("zrm_flow.state")

local kRejected, kAccepted, kNoop = 0, 1, 2

local M = {}

local function utf8_len(s)
    if not s or s == "" then return 0 end
    if utf8 and utf8.len then
        local n = utf8.len(s)
        if n then return n end
    end
    local c = 0
    for _ in s:gmatch("[%z\1-\127\194-\244][\128-\191]*") do c = c + 1 end
    return c
end

local function is_pure_ascii(s)
    return (not s) or s == "" or (s:match("^[%g%s]+$") ~= nil)
end

local function is_english_word(s)
    return s ~= nil and #s >= 2 and #s <= 24 and (s:match("^[A-Za-z][A-Za-z0-9_%-]*$") ~= nil)
end

local function is_trackable_commit(s)
    return s ~= nil and s ~= "" and ((not is_pure_ascii(s)) or is_english_word(s))
end

local function is_lower_alpha(r)
    return #r == 1 and r >= "a" and r <= "z"
end

local function is_special_mode(inp)
    if not inp or inp == "" then return false end
    local f = inp:sub(1, 1)
    if f >= "A" and f <= "Z" then return true end
    if inp:sub(1, 2) == "uU" or inp:sub(1, 2) == "cC" then return true end
    return inp:find("`", 1, true) ~= nil
end

local function top_candidates(seg, max_n)
    local out = {}
    if not seg or not seg.menu then return out end
    local menu = seg.menu
    menu:prepare(max_n)
    local limit = math.min(menu:candidate_count(), max_n)
    for i = 0, limit - 1 do
        local c = menu:get_candidate_at(i)
        if c then out[#out + 1] = c end
    end
    return out
end

local function is_chinese_menu(context)
    local comp = context.composition
    if comp:empty() then return false end
    local cands = top_candidates(comp:back(), 3)
    for i = 1, #cands do
        if not is_pure_ascii(cands[i].text) then return true end
    end
    return false
end

local function commit_candidate_at(context, engine, idx, force_full)
    local comp = context.composition
    if comp:empty() then return nil, nil, false end
    local seg = comp:back()
    local menu = seg.menu
    menu:prepare(idx + 1)
    if idx >= menu:candidate_count() then return nil, nil, false end
    local cand = menu:get_candidate_at(idx)
    local text = cand and cand.text or nil
    local inp_len = #(context.input or "")
    local is_full = (cand ~= nil and cand._end == inp_len)

    state.in_managed_commit = true
    local ok = pcall(function()
        context:select(idx)
        -- 保护后半段编码（例如 nide 里选前半段 ni -> 你时，绝不吞掉剩余 de！）
        if (is_full or force_full) and context:is_composing() then
            context:commit()
        end
    end)
    state.in_managed_commit = false

    if not ok and text and (is_full or force_full) then
        engine:commit_text(text)
        context:clear()
    end
    local finished = is_full or force_full or (not context:is_composing())
    if text and finished then
        state.push_word(text)
        state.release_normal_4key_lock()
    end
    return text, cand, finished
end

local function flip_page(context, engine, page_size)
    local comp = context.composition
    if comp:empty() then return false end
    local seg = comp:back()
    local menu = seg.menu
    local cur_page = math.floor(seg.selected_index / page_size)
    local next_start = (cur_page + 1) * page_size
    menu:prepare(next_start + page_size)
    local target = (next_start < menu:candidate_count()) and next_start or 0
    if context.highlight then
        context:highlight(target)
    else
        seg.selected_index = target
        if target > 0 then
            engine:process_key(KeyEvent("Page_Down"))
        else
            for _ = 1, cur_page do engine:process_key(KeyEvent("Page_Up")) end
        end
    end
    return true
end

local function confirm_pending_positive()
    local last = state.last_auto_commit
    if last and not last.verified then
        last.verified = true
        ipc.append_event({
            type = "implicit_positive",
            event_id = last.id,
            level = last.level,
            trigger_code = last.trigger_code,
            full_code = last.full_code,
            committed = last.committed,
            context_before = last.context_before,
        })
    end
    state.last_auto_commit = nil
end

-- 评估 L2（严格 2 键只出单字！如「我|de -> 的」「真的|ma -> 吗」）
local function evaluate_l2(code, policy, cfg)
    if #code ~= 2 or (not cfg.l2_auto_commit) or state.is_normal_4key_locked() then
        return false
    end
    if type(policy.blacklist) == "table" and policy.blacklist[code] then
        return false
    end
    local prev = state.last_committed_word or ""
    if prev ~= "" and type(policy.l2_rules) == "table" and type(policy.l2_rules[prev .. "|" .. code]) == "table" then
        local r = policy.l2_rules[prev .. "|" .. code]
        if r.word and utf8_len(r.word) == 1 then
            return true, "l2_single", r.confidence or 0.95, r.word, code
        end
    end
    if cfg.local_ai_enabled and cfg.local_predict_l2 then
        local live = ipc.get_live_predictions()
        if live and type(live.l2_by_code) == "table" and type(live.l2_by_code[code]) == "table" then
            local lp = live.l2_by_code[code]
            if lp.auto_commit and lp.word and utf8_len(lp.word) == 1 and (lp.confidence or 0) >= cfg.auto_commit_threshold then
                return true, "l2_live", lp.confidence, lp.word, code
            end
        end
    end
    return false
end

-- 评估 L4（严格 4 键只出两字词！）
local function evaluate_l4(code, seg, policy, cfg)
    if #code ~= 4 or (not cfg.l4_auto_commit) or state.is_normal_4key_locked() then
        return false
    end
    if type(policy.blacklist) == "table" and policy.blacklist[code] then
        return false
    end
    local cands = top_candidates(seg, 6)
    if #cands == 0 then return false end
    local c0 = cands[1]
    if is_pure_ascii(c0.text) or utf8_len(c0.text) ~= 2 then return false end

    local cand_texts = {}
    for i = 1, math.min(#cands, 5) do cand_texts[i] = cands[i].text end

    if c0.type == "ai_typo" then
        local t = type(policy.typo_map) == "table" and policy.typo_map[code] or nil
        if cfg.auto_commit_typo and t and t.auto_commit and (t.confidence or 0) >= cfg.auto_commit_threshold then
            return true, "l4_typo", t.confidence or 0.90, c0.text, cand_texts
        end
        return false
    end

    if c0._end ~= 4 then return false end

    if type(policy.l4_whitelist) == "table" and type(policy.l4_whitelist[code]) == "table" then
        local wl = policy.l4_whitelist[code]
        if (not wl.word) or wl.word == c0.text then
            return true, "l4_whitelist", wl.confidence or 0.98, c0.text, cand_texts
        end
    end

    if cfg.local_ai_enabled and cfg.local_predict_l4 then
        local live = ipc.get_live_predictions()
        if live and type(live.l4_by_code) == "table" and type(live.l4_by_code[code]) == "table" then
            local lp = live.l4_by_code[code]
            if lp.auto_commit and lp.word == c0.text and (lp.confidence or 0) >= cfg.auto_commit_threshold then
                return true, "l4_graph_ai", lp.confidence, c0.text, cand_texts
            end
        end
    end

    if cfg.l4_unique_auto_commit and c0.type ~= "sentence" then
        local has_other_2char = false
        for i = 2, #cands do
            local ci = cands[i]
            if ci._end == 4 and utf8_len(ci.text) == 2 and not is_pure_ascii(ci.text) then
                has_other_2char = true
                break
            end
        end
        if not has_other_2char then
            return true, "l4_unique", 0.96, c0.text, cand_texts
        end
    end

    if type(policy.word_stats) == "table" then
        local ws = policy.word_stats[code]
        if type(ws) == "table" and ws.auto_commit and ws.word == c0.text and (ws.confidence or 0) >= cfg.auto_commit_threshold then
            return true, "l4_habit", ws.confidence, c0.text, cand_texts
        end
    end

    return false
end

-- 判断当前编码首候选是否为完整真实词条（用于智能豁免第 5/7 码顶功，同时防简拼串扰）
local function has_real_full_word(seg, expected_len)
    local cands = top_candidates(seg, 1)
    if #cands == 0 then return false end
    local c0 = cands[1]
    return (not is_pure_ascii(c0.text)) and c0._end == expected_len and utf8_len(c0.text) == math.floor(expected_len / 2) and c0.type ~= "sentence"
end

-- 评估 L6（6 键三字整体词）与 L8（8 键四字整体词）
local function evaluate_l68(code, seg, policy, cfg)
    local clen = #code
    if (clen ~= 6 and clen ~= 8) or (not cfg.l68_auto_commit) or state.is_normal_4key_locked() then
        return false
    end
    if type(policy.blacklist) == "table" and policy.blacklist[code] then
        return false
    end
    local expected_chars = (clen == 6) and 3 or 4
    local lvl = (clen == 6) and "L6" or "L8"
    local cands = top_candidates(seg, 5)
    if #cands == 0 then return false end
    local c0 = cands[1]
    if is_pure_ascii(c0.text) or c0._end ~= clen or utf8_len(c0.text) ~= expected_chars then
        return false
    end
    local cand_texts = {}
    for i = 1, math.min(#cands, 5) do cand_texts[i] = cands[i].text end

    if type(policy.l68_rules) == "table" and type(policy.l68_rules[code]) == "table" then
        local r = policy.l68_rules[code]
        if (not r.word) or r.word == c0.text then
            return true, lvl, "l68_rule", r.confidence or 0.96, c0.text, cand_texts
        end
    end
    if c0.type ~= "sentence" then
        local has_other = false
        for i = 2, #cands do
            local ci = cands[i]
            if ci._end == clen and utf8_len(ci.text) == expected_chars and not is_pure_ascii(ci.text) then
                has_other = true
                break
            end
        end
        if not has_other then
            return true, lvl, "l68_unique", 0.96, c0.text, cand_texts
        end
    end
    return false
end

local function emit_correction_if_pending(raw_code, text)
    local pc = state.pending_correction
    if pc and (os.clock() - pc.clock) <= config.correction_pair_sec then
        ipc.append_event({
            type = "correction_pair",
            event_id = pc.event_id or "",
            wrong_code = pc.code,
            wrong_word = pc.word,
            right_code = raw_code,
            right_word = text,
            context_before = pc.context_before,
        })
        state.pending_correction = nil
    end
end

function M.init(env)
    env.commit_conn = env.engine.context.commit_notifier:connect(function(c)
        if state.in_managed_commit then return end
        local text = c:get_commit_text()
        local raw_code = state.last_input_seen or ""
        state.release_normal_4key_lock()
        if not text or text == "" then return end
        local prev = state.last_committed_word or ""
        state.push_word(text)
        emit_correction_if_pending(raw_code, text)

        if raw_code ~= "" and is_trackable_commit(text) then
            local low_code = raw_code:lower()
            local offer = state.semantic_typo_offer
            if offer and offer.code == low_code and offer.word == text and offer.correct_code ~= "" then
                ipc.append_event({
                    type = "semantic_typo_pick",
                    wrong_code = low_code,
                    correct_code = offer.correct_code,
                    committed = text,
                    selected_index = 1,
                    context_before = prev,
                    context_window = state.context_window(),
                })
                state.semantic_typo_offer = nil
            else
                ipc.append_event({
                    type = "manual_commit",
                    code = low_code,
                    committed = text,
                    context_before = prev,
                    context_window = state.context_window(),
                })
            end
        end
        state.semantic_typo_offer = nil
        state.last_input_seen = ""
    end)
end

function M.fini(env)
    if env.commit_conn then env.commit_conn:disconnect() end
end

local HANDLED_NON_ALPHA = {
    BackSpace = true,
    Return = true,
    space = true,
    comma = true,
    period = true,
    exclam = true,
    question = true,
    semicolon = true,
}

function M.func(key, env)
    if key:release() or key:ctrl() or key:alt() or key:super() then return kNoop end
    local repr = key:repr()
    -- 功能键（如 F4、方向键、Shift、Tab 等）零 I/O 毫秒直通，绝不干扰方案选单与系统热键
    if not (is_lower_alpha(repr) or HANDLED_NON_ALPHA[repr]) then
        return kNoop
    end
    local engine = env.engine
    local context = engine.context
    if context:get_option("ascii_mode") then return kNoop end

    local policy = ipc.get_policy(config.policy_reload_interval)
    local cfg = config.merged(policy)
    if not cfg.enabled then return kNoop end

    local inp = context.input or ""
    if inp ~= "" then state.last_input_seen = inp end
    if is_special_mode(inp) then return kNoop end

    -- ==================== 分支 A：空编码状态（固定撤回键 v / 一键替换 u,i / 隐式反馈） ====================
    if inp == "" then
        local last = state.last_auto_commit
        if last then
            local elapsed = os.clock() - last.clock
            if elapsed <= cfg.undo_window_sec and ipc.is_companion_alive(cfg.heartbeat_ttl_sec) then
                -- 固定撤回键 v：删掉误上屏词 -> 还原刚敲过的前缀（如 ni 或 wock）-> 锁定本次为纯正常 4 键模式！
                if repr == cfg.key_undo_page then
                    state.activate_normal_4key_lock()
                    ipc.send_urgent_cmd({
                        cmd = "undo_normal4",
                        event_id = last.id,
                        delete_chars = last.char_len,
                        restore_code = last.trigger_code,
                        level = last.level,
                    })
                    ipc.append_event({
                        type = "explicit_undo_normal4",
                        event_id = last.id,
                        level = last.level,
                        trigger_code = last.trigger_code,
                        full_code = last.full_code,
                        wrong_text = last.committed,
                        context_before = last.context_before,
                    })
                    state.last_auto_commit = nil
                    return kAccepted
                -- L4 后按 u/i 一步直接替换成第 2 / 第 3 候选
                elseif last.level == "L4" and repr == cfg.key_select_2 and last.candidates[2] then
                    local repl = last.candidates[2]
                    ipc.send_urgent_cmd({
                        cmd = "undo_replace",
                        event_id = last.id,
                        delete_chars = last.char_len,
                        replace_text = repl,
                    })
                    ipc.append_event({
                        type = "explicit_undo_replace",
                        event_id = last.id,
                        level = "L4",
                        trigger_code = last.trigger_code,
                        full_code = last.full_code,
                        wrong_text = last.committed,
                        right_text = repl,
                        picked_rank = 2,
                        context_before = last.context_before,
                    })
                    state.last_committed_word = repl
                    state.last_auto_commit = nil
                    return kAccepted
                elseif last.level == "L4" and repr == cfg.key_select_3 and last.candidates[3] then
                    local repl = last.candidates[3]
                    ipc.send_urgent_cmd({
                        cmd = "undo_replace",
                        event_id = last.id,
                        delete_chars = last.char_len,
                        replace_text = repl,
                    })
                    ipc.append_event({
                        type = "explicit_undo_replace",
                        event_id = last.id,
                        level = "L4",
                        trigger_code = last.trigger_code,
                        full_code = last.full_code,
                        wrong_text = last.committed,
                        right_text = repl,
                        picked_rank = 3,
                        context_before = last.context_before,
                    })
                    state.last_committed_word = repl
                    state.last_auto_commit = nil
                    return kAccepted
                end
            end

            if repr == "BackSpace" and elapsed <= cfg.implicit_backspace_sec then
                -- 普通退格默认视为「改措辞」，绝不惩罚规则或降级；仅在 6 秒内紧接重打同码改选异词时才算误触
                ipc.append_event({
                    type = "editorial_backspace",
                    event_id = last.id,
                    level = last.level,
                    trigger_code = last.trigger_code,
                    full_code = last.full_code,
                    wrong_text = last.committed,
                    context_before = last.context_before,
                })
                state.pending_correction = {
                    event_id = last.id,
                    code = last.full_code,
                    word = last.committed,
                    context_before = last.context_before,
                    clock = os.clock(),
                }
                state.last_auto_commit = nil
                return kNoop
            end

            if is_lower_alpha(repr) or repr == "Return" or repr == "space" or repr == "comma" or repr == "period" then
                confirm_pending_positive()
            end
        end

        -- 同步分句标点、回车与普通退格到后台整句状态机
        if repr == "Return" then
            ipc.append_event({ type = "sentence_boundary", char = "\n" })
        elseif repr == "period" or repr == "exclam" or repr == "question" or repr == "semicolon" then
            ipc.append_event({ type = "sentence_boundary", char = "。" })
        elseif repr == "comma" then
            ipc.append_event({ type = "sentence_boundary", char = "，" })
        elseif repr == "BackSpace" then
            ipc.append_event({ type = "raw_backspace", count = 1 })
        end
        return kNoop
    end

    -- ==================== 分支 B：正在编码状态 ====================
    local len = #inp
    local page_size = engine.schema.page_size or cfg.page_size or 3

    -- B1. 偶数码长位 (2/4/6)：u=第2选，i=第3选，v=翻页（零小指、零数字键）
    if (len % 2 == 0) and is_chinese_menu(context) then
        if repr == cfg.key_select_2 or repr == cfg.key_select_3 then
            local seg = context.composition:back()
            local cur_page = math.floor(seg.selected_index / page_size)
            local offset = (repr == cfg.key_select_2) and 1 or 2
            local target_idx = cur_page * page_size + offset
            local prev = state.last_committed_word or ""
            local committed, _, finished = commit_candidate_at(context, engine, target_idx, false)
            if committed then
                if finished then
                    emit_correction_if_pending(inp, committed)
                    local low_inp = inp:lower()
                    local offer = state.semantic_typo_offer
                    if offer and offer.code == low_inp and offer.word == committed and offer.correct_code ~= "" then
                        ipc.append_event({
                            type = "semantic_typo_pick",
                            wrong_code = low_inp,
                            correct_code = offer.correct_code,
                            committed = committed,
                            selected_index = target_idx,
                            selected_key = repr,
                            context_before = prev,
                            context_window = state.context_window(),
                        })
                        state.semantic_typo_offer = nil
                    else
                        ipc.append_event({
                            type = "manual_select",
                            code = inp,
                            committed = committed,
                            selected_index = target_idx,
                            selected_key = repr,
                            context_before = prev,
                            context_window = state.context_window(),
                        })
                    end
                    state.last_input_seen = ""
                else
                    state.last_input_seen = context.input or ""
                end
            end
            return kAccepted
        elseif repr == cfg.key_undo_page then
            flip_page(context, engine, page_size)
            return kAccepted
        end
    end

    -- B2. 智能顶功：
    --   - len == 4 敲第 5 码：若前 4 码是真实两字词且不是已注册 L6/L8 前缀 -> 顶屏；否则放行继续打 6/8 码整体词！
    --   - len == 6 敲第 7 码：若前 6 码是真实三字词且不是 L8 前缀 -> 顶屏；否则放行继续打 8 码四字词！
    --   - len == 8 敲第 9 码：顶屏开启下一词！
    if (len == 4 or len == 6 or len == 8) and cfg.auto_push_5th_key and is_lower_alpha(repr) and is_chinese_menu(context) then
        local seg = context.composition:back()
        local is_l68_prefix = (type(policy.l68_prefixes) == "table" and policy.l68_prefixes[inp] == true)
        local should_push = (len == 8) or ((not is_l68_prefix) and has_real_full_word(seg, len))
        if should_push then
            local sel_idx = seg.selected_index or 0
            local prev = state.last_committed_word or ""
            local committed = commit_candidate_at(context, engine, sel_idx, true)
            if committed then
                emit_correction_if_pending(inp, committed)
                ipc.append_event({
                    type = "auto_push",
                    code = inp,
                    committed = committed,
                    selected_index = sel_idx,
                    context_before = prev,
                    context_window = state.context_window(),
                })
                state.last_input_seen = repr
                context:push_input(repr)
                return kAccepted
            end
        end
    end

    -- B3. 第 2 码落键：评估 L2 两键单字直出（如 我+de -> 的、输入+fa -> 法）
    if len == 1 and cfg.l2_auto_commit and (not state.is_normal_4key_locked()) and is_lower_alpha(repr) then
        local prev = state.last_committed_word or ""
        context:push_input(repr)
        local new_code = context.input or ""
        state.last_input_seen = new_code
        local ok_l2, reason, conf, word, full_code = evaluate_l2(new_code, policy, cfg)
        if ok_l2 and word then
            local ev_id = state.next_event_id()
            state.in_managed_commit = true
            engine:commit_text(word)
            context:clear()
            state.in_managed_commit = false
            state.push_word(word)
            state.last_auto_commit = {
                id = ev_id,
                level = "L2",
                trigger_code = new_code,
                full_code = full_code or new_code,
                committed = word,
                char_len = utf8_len(word),
                candidates = { word },
                context_before = prev,
                reason = reason,
                confidence = conf or 0.95,
                clock = os.clock(),
                verified = false,
            }
            ipc.append_event({
                type = "auto_commit",
                event_id = ev_id,
                level = "L2",
                trigger_code = new_code,
                full_code = full_code or new_code,
                committed = word,
                candidates = { word },
                reason = reason,
                confidence = conf or 0.95,
                context_before = prev,
                context_window = state.context_window(),
            })
            state.last_input_seen = ""
        end
        return kAccepted
    end

    -- B4. 第 4 码落键：评估 L4 四键直出
    if len == 3 and cfg.l4_auto_commit and (not state.is_normal_4key_locked()) and is_lower_alpha(repr) then
        local prev = state.last_committed_word or ""
        context:push_input(repr)
        local new_code = context.input or ""
        state.last_input_seen = new_code
        local comp = context.composition
        if not comp:empty() and #new_code == 4 then
            local ok_l4, reason, conf, word, cand_texts = evaluate_l4(new_code, comp:back(), policy, cfg)
            if ok_l4 then
                local committed = commit_candidate_at(context, engine, 0, true)
                if committed then
                    local ev_id = state.next_event_id()
                    state.last_auto_commit = {
                        id = ev_id,
                        level = "L4",
                        trigger_code = new_code,
                        full_code = new_code,
                        committed = committed,
                        char_len = utf8_len(committed),
                        candidates = cand_texts or { committed },
                        context_before = prev,
                        reason = reason,
                        confidence = conf or 0.95,
                        clock = os.clock(),
                        verified = false,
                    }
                    ipc.append_event({
                        type = "auto_commit",
                        event_id = ev_id,
                        level = "L4",
                        trigger_code = new_code,
                        full_code = new_code,
                        committed = committed,
                        candidates = cand_texts or { committed },
                        reason = reason,
                        confidence = conf or 0.95,
                        context_before = prev,
                        context_window = state.context_window(),
                    })
                    state.last_input_seen = ""
                end
            end
        end
        return kAccepted
    end

    -- B5. 第 6 码 / 第 8 码落键：评估 L6 三字整体词 / L8 四字整体词直出
    if (len == 5 or len == 7) and cfg.l68_auto_commit and (not state.is_normal_4key_locked()) and is_lower_alpha(repr) then
        local prev = state.last_committed_word or ""
        context:push_input(repr)
        local new_code = context.input or ""
        state.last_input_seen = new_code
        local comp = context.composition
        if not comp:empty() and (#new_code == 6 or #new_code == 8) then
            local ok68, lvl, reason, conf, word, cand_texts = evaluate_l68(new_code, comp:back(), policy, cfg)
            if ok68 then
                local committed = commit_candidate_at(context, engine, 0, true)
                if committed then
                    local ev_id = state.next_event_id()
                    state.last_auto_commit = {
                        id = ev_id,
                        level = lvl,
                        trigger_code = new_code,
                        full_code = new_code,
                        committed = committed,
                        char_len = utf8_len(committed),
                        candidates = cand_texts or { committed },
                        context_before = prev,
                        reason = reason,
                        confidence = conf or 0.96,
                        clock = os.clock(),
                        verified = false,
                    }
                    ipc.append_event({
                        type = "auto_commit",
                        event_id = ev_id,
                        level = lvl,
                        trigger_code = new_code,
                        full_code = new_code,
                        committed = committed,
                        candidates = cand_texts or { committed },
                        reason = reason,
                        confidence = conf or 0.96,
                        context_before = prev,
                        context_window = state.context_window(),
                    })
                    state.last_input_seen = ""
                end
            end
        end
        return kAccepted
    end

    return kNoop
end

return M
