-- Snapshot ranking evidence before yielding a menu. No async result can refresh it.
local config = require("zrm_flow.config")
local ipc = require("zrm_flow.ipc")
local state = require("zrm_flow.state")
local lex = require("zrm_flow.lexicon")
local decoder = require("zrm_flow.decoder")
local M = {}

local function full(c,n)
    return c.start==0 and c._end==n and utf8.len(c.text)*2==n
          and not c.text:find("[a-zA-Z0-9]") and c.type~="zrm_sem_typo"
end

local function conditioned(code, rows, packet, log)
    local scores=packet and packet.groups[code]
    if not scores or not rows[1] or not full(rows[1],#code) or not scores[rows[1].text] then return end
    local best,runner=-math.huge,-math.huge
    local winner,values,position=nil,{},0
    local eligible=0
    for _,c in ipairs(rows) do
        if full(c,#code) and not values[c.text] then
            local v=scores[c.text]
            eligible=eligible+1
            -- Refuse to skip an unscored native alternative on the first page.
            if not v and eligible<=3 then log.reason="partial";return end
            if v then
                values[c.text]=v
                if v>best then runner,best,winner,position=best,v,c.text,eligible
                elseif v>runner then runner=v end
            end
        end
    end
    if runner==-math.huge then return end
    if #code==2 then
        -- If the intended winner isn't in this menu, don't promote a runner-up.
        for _,value in pairs(scores) do
            if value>best then log.reason="partial";return end
        end
    end
    log.model,log.ms,log.scores=packet.model,packet.ms,values
    log.gap=best-runner
    if log.gap<packet.gap*(position>3 and 2 or 1) then log.reason="close";return end
    log.reason="whole_word"
    return winner
end

-- All options have the same first word. The model scored only the
-- remaining word under that prefix. Scores from other anchors cannot vote.
local function rank_pair(code,words,favorite,packet,pres)
    local scores=packet and packet.groups[code]
    if not scores then return end
    local values,ranked={},{}
    for _,word in ipairs(words) do
        if not scores[word] then pres.reason="partial";return end
        values[word]=scores[word]
        ranked[#ranked+1]={word,scores[word]+(word==favorite and 1 or 0)}
    end
    table.sort(ranked,function(a,b) return a[2]>b[2] end)
    local top,nextrow=ranked[1],ranked[2]
    pres.model,pres.ms,pres.scores=packet.model,packet.ms,values
    pres.gap=top[2]-nextrow[2]
    if top[1]==words[1] then pres.reason="pair_kept";return end
    -- When both alternatives agree on character three and decisively
    -- defeat the original, keep the close variant on the same page.
    local shared=#ranked==3 and ranked[3][1]==words[1] and
        nextrow[2]-ranked[3][2]>=2 and top[1]:sub(1,utf8.offset(top[1],4)-1)==
        nextrow[1]:sub(1,utf8.offset(nextrow[1],4)-1)
    if pres.gap<packet.gap and not shared and not (favorite==top[1] and pres.gap>=.5) then
        pres.reason="close";return
    end
    pres.reason=shared and "pair_shared" or "pair_model"
    return top[1]
end

-- Join two frequent dictionary entries sharing the middle syllable.
-- The joined text must match both spans. A competing native reading
-- with comparable evidence wins the tie even when the model is late.
local function overlap(code,head,policy,packet,pres)
    if (#code~=6 and #code~=8) or not head or not full(head,#code) or not lex.valid(code) then return end
    local whole=lex.exact(code)
    if whole and whole[1][2]>=100 then return end
    if head.type~="sentence" and head.type~="user_phrase" and
        not (whole and whole[1][1]==head.text) then return end
    local left,tail,front=code:sub(1,-5),code:sub(-4),code:sub(1,-3)
    for _,part in ipairs({left,tail,front,code}) do
        if (policy.pin_words or {})[part] or (policy.blacklist or {})[part]
            or (policy.l68_rules or {})[part] or (policy.domain_terms or {})[part]
            or (policy.l4_whitelist or {})[part] then return end
    end
    local prefix,suffix=lex.exact(front),lex.exact(tail)
    if not prefix or not suffix then return end
    local options,weight={},{}
    for i=1,math.min(#prefix,3) do
        local stem=prefix[i][1]
        local last=stem:sub(utf8.offset(stem,-1))
        for j=1,math.min(#suffix,3) do
            local word=suffix[j][1]
            if word:sub(1,#last)==last then
                local joined=stem..word:sub(#last+1)
                local freq=math.min(prefix[i][2],suffix[j][2])
                if freq>=3000 then
                    options[#options+1]=joined
                    weight[joined]=freq
                end
            end
        end
    end
    if #options==0 then return end
    local scores=packet and packet.groups["l"..code]
    if scores and scores[head.text] then
        local word,best,runner=nil,-math.huge,-math.huge
        for w,v in pairs(scores) do
            if v>best then runner,best,word=best,v,w
            elseif v>runner then runner=v end
        end
        if word and weight[word] and runner~=-math.huge and word~=head.text and best-runner>=2.5 then
            pres.reason,pres.model,pres.ms,pres.gap="continuation",packet.model,packet.ms,best-runner
            pres.scores,pres.continuation=scores,word
            return word
        end
        return
    end
    if whole or weight[head.text] then return end
    local best,runner,word=0,0
    for _,w in ipairs(options) do
        local v=weight[w]
        if v>best then runner,best,word=best,v,w
        elseif v>runner then runner=v end
    end
    -- With no timely score, only replace a dictionary prefix followed by
    -- an unsupported tail; never force an unrelated segmentation.
    if best<15000 or best<3*runner then return end
    local stem=head.text:sub(1,utf8.offset(head.text,-1)-1)
    for i=1,math.min(#prefix,3) do
        if prefix[i][1]==stem and word:sub(1,utf8.offset(word,-2)-1)==
            head.text:sub(1,utf8.offset(head.text,-2)-1) then
            pres.reason,pres.continuation="overlap",word
            return word
        end
    end
end

function M.func(input,env)
    local raw=env.engine.context.input or ""
    local held=state.held
    if held and held.scope==state.scope and #raw>8 and raw:sub(1,8)==held.raw then
        for _,row in ipairs(held.rows) do
            yield(Candidate(row.kind,0,row.stop,row.text,row.comment))
        end
        return
    end
    state.presentation,state.semantic_typo_offer=nil,nil
    local policy=ipc.get_policy(config.policy_reload_interval)
    local cfg=config.merged(policy)
    local code=lex.canonical(raw)
    if not cfg.enabled or not raw:match("^[a-z]+$") or (policy.blacklist or {})[code] then
        for c in input:iter() do yield(c) end
        return
    end
    -- No live hint spans just one key. Keep the L2 prefetch below, but leave
    -- the prediction file alone until there is a complete syllable.
    local live=#raw>=2 and ipc.get_live_predictions(state.scope) or nil
    local target,badge,source=decoder.target(code,policy,live,state.last_committed_word)
    local offer=decoder.correction(raw,policy,live)
    state.semantic_typo_offer=offer
    local settings=policy.settings or {}
    local chars=settings.conditional_chars and #raw<=2 and state.last_committed_word~=""
    if chars and #raw==1 then
        -- A selection (including Space) ends a word, not the current draft.
        -- No text from the draft is copied into the request.
        state.request=ipc.prefetch(state.scope,raw,{})
    end
    local active=chars or (settings.conditional_enabled and #raw>=3 and #raw<=8)
    local prefix=active and #raw>=3 and #raw%2==1
    local capture=(chars and #raw==2) or (#raw>=4 and #raw<=8 and #raw%2==0)
    if not target and not offer and not prefix and not capture then
        for c in input:iter() do yield(c) end
        return
    end
    local packet
    if capture and active then
        packet=ipc.whole_word(state.scope,state.request,raw)
        if chars and not target and not offer and not (packet and packet.groups[code]) then
            for c in input:iter() do yield(c) end
            return
        end
    end
    local buffer,seen,flushed={}, {},false
    local function send(c)
        local id=c.text.."@"..c._end
        if not seen[id] then
            seen[id]=true
            yield(c)
        end
    end
    local function flush()
        flushed=true
        local native={}
        for _,c in ipairs(buffer) do
            if prefix or full(c,#raw) then native[#native+1]=c.text end
        end
        if prefix then
            state.request=ipc.prefetch(state.scope,raw,native)
        end
        local pres={raw=raw,native=native,reason=target and "priority" or "native",
                    policy=policy.version, prediction=live and live.version or nil}
        if capture then
            local words,favorite=decoder.pairs(code,buffer[1],policy)
            if words then
                pres.pairs=words
                for i=2,#words do
                    local candidate=Candidate("zrm_pair",0,#raw,words[i],"")
                    candidate.preedit=buffer[1].preedit
                    table.insert(buffer,i,candidate)
                end
            end
            if active and source=="history" and #raw<=4 and packet then
                -- A generic usage count is a fallback, not a manual pin.
                local scores=packet.groups[code]
                if scores and scores[target] then
                    local candidate=conditioned(code,buffer,packet,pres)
                    if candidate and candidate~=target and pres.gap>=2*packet.gap
                        and scores[candidate]-scores[target]>=2*packet.gap then
                        target,badge,pres.reason=candidate,"预测","context_over_history"
                    else pres.reason="priority" end
                end
            elseif active and not target then
                pres.reason="unavailable"
                target=not favorite and overlap(code,buffer[1],policy,packet,pres) or nil
                if target then
                    local candidate=Candidate("zrm_look",0,#raw,target,"")
                    candidate.preedit=buffer[1].preedit
                    table.insert(buffer,2,candidate)
                elseif words then
                    target=rank_pair(code,words,favorite,packet,pres)
                else
                    target=conditioned(code,buffer,packet,pres)
                end
                if target then badge="预测" end
            end
            state.presentation=pres
        end
        local winner
        for _,c in ipairs(buffer) do
            if c._end==#raw and c.start==0 and c.text==target then winner=c; break end
        end
        winner=winner or buffer[1]
        pres.first=winner and winner.text or nil
        if winner then
            if winner.text==target and badge and cfg.show_ai_badge and (winner.comment or "")=="" then
                local marked=Candidate(winner.type,winner.start,winner._end,winner.text,badge)
                marked.preedit=winner.preedit
                send(marked)
            else send(winner) end
        end
        if offer and (not winner or winner.text~=offer.word) then
            if offer.weak and not offer.contextual and winner then
                for _,row in ipairs(buffer) do
                    if row~=winner and row.text~=winner.text and row.text~=offer.word then
                        send(row)
                        break
                    end
                end
            end
            send(Candidate("zrm_sem_typo",0,#raw,offer.word,cfg.show_ai_badge and "纠" or ""))
        end
        for _,c in ipairs(buffer) do send(c) end
    end
    local limit=target and 15 or ((prefix or (chars and capture)) and 8 or (capture and 6 or 1))
    for c in input:iter() do
        if c.type~="zrm_sem_typo" then
            if flushed then
                if not seen[c.text.."@"..c._end] then yield(c) end
            else
                buffer[#buffer+1]=c
                if #buffer>=limit then flush() end
            end
        end
    end
    if not flushed then flush() end
end
return M
