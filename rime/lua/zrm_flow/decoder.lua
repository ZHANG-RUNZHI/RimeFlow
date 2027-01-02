-- A boundary decision is always driven by the next coding key. Dictionary
-- weights are relative evidence, never permission to commit on reaching a length.
local keys = require("zrm_flow.keys")
local lex = require("zrm_flow.lexicon")
local M = {}

local function get(t,k) return t and t[k] end
local function prediction(live,c)
    if not live then return end
    return get(#c==2 and live.l2_by_code or live.l4_by_code,c) or get(live.en_by_code,c)
end

function M.target(code,policy,live,prev)
    if get(policy.blacklist,code) then return end
    local pin=get(policy.pin_words,code)
    if pin then return pin end
    local fixed=get(policy.l2_rules,(prev or "").."|"..code) or get(policy.l68_rules,code)
    if fixed and (fixed.source=="user" or fixed.source=="user_locked") then return fixed.word end
    local pred=prediction(live,code)
    if pred and pred.promote~=false then return pred.word,"预测" end
    local pref=fixed or get(policy.l4_whitelist,code) or get(policy.english_habits,code)
    if pref and pref.word~="" then return pref.word end
    local ws=get(policy.word_stats,code)
    if ws and (ws.commits or 0)>=2 and (ws.confidence or 0)>=0.80 then
        return ws.word,nil,"history"
    end
end

local function swapped(c,i)
    return c:sub(1,i-1)..c:sub(i+1,i+1)..c:sub(i,i)..c:sub(i+2)
end

local function first(text,n)
    local pos=utf8.offset(text,n+1)
    return pos and text:sub(1,pos-1) or text
end

-- Only expand an existing full-span reading. Both halves must already be
-- exact dictionary words. Never turn a partial match or repair into a push.
function M.pairs(code,head,policy)
    if #code~=8 or not head or head.start~=0 or head._end~=8 or
        (head.type~="sentence" and head.type~="user_phrase") or
        utf8.len(head.text)~=4 or lex.exact(code) or get(policy.l68_rules,code) or
        get(policy.domain_terms,code) or not lex.valid(code) then return end
    local left,right=code:sub(1,4),code:sub(5)
    if get(policy.blacklist,left) or get(policy.blacklist,right) then return end
    local prefix=first(head.text,2)
    local function contains(list,word)
        for _,row in ipairs(list or {}) do if row[1]==word then return true end end
    end
    local tails=lex.exact(right)
    if not tails or #tails<2 or not contains(lex.exact(left),prefix) then return end
    if not contains(tails,head.text:sub(#prefix+1)) then
        -- Include a 3+1 native path when comparing 2+2 readings. Both
        -- prefixes must be real, and the final syllable must match.
        if not contains(lex.exact(code:sub(1,6)),first(head.text,3))
            or head.text:sub(utf8.offset(head.text,4))~=keys.first_chars[code:sub(7)] then return end
    end
    local pref=get(policy.pin_words,right)
    local ws=get(policy.word_stats,right)
    if not pref and ws and ws.commits>=2 and ws.confidence>=.8 then pref=ws.word end
    pref=pref or get(policy.pair_preferences,right)
    local words={head.text}
    local favorite
    if pref and contains(tails,pref) then
        favorite=prefix..pref
        if favorite~=head.text then words[2]=favorite end
    end
    for _,row in ipairs(tails) do
        if #words>=3 then break end
        local word=prefix..row[1]
        if word~=head.text and word~=favorite then words[#words+1]=word end
    end
    return words,favorite
end

function M.push(raw,nextkey,text,policy,live,kind)
    local n=#raw
    if n<2 or n>8 or n%2~=0 or not nextkey:match("^[a-z]$") then return end
    local c,settings=lex.canonical(raw),policy.settings or {}
    if get(policy.blacklist,c) or not lex.valid(c) or utf8.len(text)*2~=n then return end
    if n==8 then return n,text end
    local extended=c..nextkey
    if get(policy.l68_prefixes,extended) then return end
    if n==2 then
        local rule=get(policy.single_push_map,c)
        if settings.single_push_enabled==false or not rule or rule.word~=text or
            get(policy.single_push_exemptions,extended) or lex.prefix(extended)>0 then return end
        -- An explicitly learned boundary can give way to a swapped final/initial.
        if settings.semantic_typo_enabled~=false and lex.prefix(swapped(extended,n))>0 then return end
        return n,text
    end
    local entries=lex.exact(c)
    local weight=entries and entries[1][2] or 0
    local pred=prediction(live,c)
    if pred and pred.promote==false and #(pred.candidates or {})>1 then return end
    -- Keep a possible three-character word intact until its final arrives.
    if n==4 and lex.protected_prefix(extended) then return end
    -- A competing word can also begin at syllable three. Retain the next
    -- vowel when that split is plausible, unless the user fixed this word.
    if n==6 and lex.protected_prefix(c) and kind~="sentence" and
        text:sub(utf8.offset(text,3))~=keys.first_chars[c:sub(5)] and
        not get(policy.l68_rules,c) and not get(policy.pin_words,c) and
        lex.prefix(extended:sub(5))>=5000 then return end
    -- Only defer a real boundary conflict. A common alternate reading
    -- of the last syllable may start the next word (要和 / 要喝茶).
    if settings.conditional_enabled and entries and not get(policy.pin_words,c) and not get(policy.l68_rules,c)
        and not get(policy.domain_terms,c) and not get(policy.l4_whitelist,c)
        and lex.prefix(extended:sub(n-1))>=5000 then
        local stem=first(text,n/2-1)
        if n==6 and lex.exact(c:sub(1,4)) and lex.prefix(extended:sub(5))>=100000
            and text:sub(utf8.offset(text,3))==keys.first_chars[c:sub(5)] then return end
        for i=1,math.min(3,#entries) do
            local row=entries[i]
            if row[1]~=text and first(row[1],n/2-1)==stem and row[2]>=math.max(3000,weight*.10)
                and (n==6 or weight<400000) then
                return
            end
        end
    end
    local threshold=math.max(500,weight*.12)
    if lex.prefix(extended)>=threshold then return end
    -- Cross-syllable transpositions must be checked before the short word
    -- becomes irreversible. A swap at positions 4/5 persists at key 7.
    if settings.semantic_typo_enabled~=false then
        for i=2,n,2 do
            if extended:sub(i,i)~=extended:sub(i+1,i+1) then
                local alt=swapped(extended,i)
                if get(policy.l68_prefixes,alt) or lex.prefix(alt)>=math.max(5000,threshold) then return end
            end
        end
    end
    if n==4 then
        if kind=="sentence" and not entries then return end
        if get(policy.pseudo_split_map,c) and settings.pseudo_split_enabled~=false then return end
        local tail=lex.prefix(extended:sub(3))
        if tail>0 and (weight<tail*.28 or c:sub(3)=="yi" or c:sub(1,2)=="de") then return end
        if entries and entries[2] and entries[2][2]>=weight*.75 and not get(policy.pin_words,c)
            and not (pred and pred.promote~=false and pred.word==text) then return end
    else
        local tail=lex.exact(c:sub(3))
        if tail and settings.single_push_enabled~=false and not get(policy.l68_rules,c)
            and tail[1][2]>weight and text:sub(#first(text,1)+1)==tail[1][1] then
            return 2,first(text,1)
        end
        if not entries and not get(policy.l68_rules,c) and kind=="sentence" then
            local part=lex.exact(c:sub(1,4))
            if part and part[1][1]==first(text,2) then return 4,part[1][1] end
            return
        end
    end
    return n,text
end

-- Explore a bounded one-edit neighborhood. No iteration over the user's
-- dictionary, history, predictions or all previous typo records.
function M.correction(raw,policy,live)
    local n=#raw
    if (n~=4 and n~=6 and n~=8) or get(policy.blacklist,raw)
        or (policy.settings or {}).semantic_typo_enabled==false then return end
    local code=lex.canonical(raw)
    local original=lex.exact(code)
    local best,score=nil,-math.huge
    local function consider(candidate,word,points,personal,contextual)
        if not word or word=="" or candidate==code or get(policy.blacklist,candidate) then return end
        if original then
            for _,row in ipairs(original) do if word==row[1] then return end end
        end
        if points>score or (points==score and candidate<best.correct_code) then
            score=points
            local swap=false
            for pos=1,n-1 do
                if swapped(raw,pos)==candidate then swap=true;break end
            end
            best={code=raw,word=word,correct_code=candidate,personal=personal,
                  swap=swap,weak=original~=nil,contextual=contextual}
        end
    end
    local learned=get(policy.typo_map,raw)
    if learned then
        for _,entry in ipairs(learned.candidates or {learned}) do
            local target=entry.correct_code or ""
            local hint=prediction(live,target)
            local bonus=hint and hint.word==entry.word and hint.promote~=false and 5 or 0
            consider(target,entry.word,20+math.log(1+(entry.occurrences or 1))+bonus,true)
        end
    end
    -- Retain the specific final-nasal habit for a familiar word, without
    -- opening every valid word to all its keyboard neighbors.
    if original then
        if best then return best end
        local nasal=keys.nasal[code:sub(-2)] or {}
        for final in pairs(nasal) do
            local alt=code:sub(1,-3)..final
            local stat=get(policy.word_stats,alt)
            if stat and (stat.commits or 0)>=2 then
                consider(alt,stat.word,14+math.log(1+stat.commits),true,true)
            end
        end
        if not live or not live.l4_by_code or not next(live.l4_by_code) then return best end
    end
    local function visit(variant,penalty,personal)
        local alt=lex.canonical(variant)
        if alt==code or not lex.valid(alt) then return end
        local hint=prediction(live,alt)
        if hint and hint.promote~=false and (not original or (hint.confidence or 0)>=.55) then
            consider(variant,hint.word,16+3*(hint.confidence or 0)-penalty,true,true)
        end
        if original then return end
        local stat=get(policy.word_stats,alt)
        if stat then
            for _,entry in ipairs(stat.candidates or {stat}) do
                if (entry.commits or 0)>=2 then
                    consider(variant,entry.word,14+math.log(1+entry.commits)-penalty,true)
                end
            end
        end
        local words=lex.exact(alt)
        if words then
            local row=words[1]
            consider(variant,row[1],math.log(1+row[2])-penalty+(personal and 4 or 0),personal)
        end
    end
    for i=1,n-1 do
        if raw:sub(i,i)~=raw:sub(i+1,i+1) then visit(swapped(raw,i),0,false) end
    end
    for i=1,n do
        local k=raw:sub(i,i)
        local role=i%2==0 and "final" or "initial"
        local nearby=keys.neighbors[k] or {}
        local nasal=i%2==0 and keys.nasal[code:sub(i-1,i)] or nil
        for b=97,122 do
            local dst=string.char(b)
            local hits=get(policy.key_confusions,role..":"..k..">"..dst)
            local distance=nearby[dst]
            local paired=nasal and nasal[code:sub(i-1,i-1)..dst]
            if hits or distance or paired then
                local penalty=hits and .1 or paired and .65 or distance
                visit(raw:sub(1,i-1)..dst..raw:sub(i+1),penalty,hits~=nil)
            end
        end
    end
    return best
end
return M
