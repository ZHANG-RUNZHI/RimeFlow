-- zrm_flow/policy_cache.lua
-- 冷启动默认策略（零预设起步，严格 2 键=单字，4 键=两字词）

return {
    version = 1,
    settings = {
        enabled = true,
        l4_auto_commit = false,
        l4_unique_auto_commit = false,
        l2_auto_commit = false,
        l68_auto_commit = false,
        auto_push_5th_key = true,
        auto_commit_threshold = 0.90,
        auto_commit_typo = false,
        semantic_typo_enabled = true,
        local_ai_enabled = true,
        local_predict_l2 = true,
        local_predict_l4 = true,
        undo_window_sec = 4.5,
        show_ai_badge = true,
    },
    l4_whitelist = {},
    l2_rules = {},
    l68_rules = {},
    l68_prefixes = {},
    blacklist = {},
    domain_terms = {},
    pin_words = {},
    english_habits = {},
    word_stats = {},
    typo_map = {},
    key_confusions = {},
}
