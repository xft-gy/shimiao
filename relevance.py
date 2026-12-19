"""Local lexical signals for short Chinese/English video searches.

Only the query is expanded. The text and time returned to a reader always
come from the original passage.
"""

from __future__ import annotations

import math
import re
import unicodedata
from array import array
from collections import Counter, defaultdict


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


# Function words are very common at the start of spoken questions. Matching
# "几个 ... 怎么" is much weaker than matching the objects and action verbs.
_FILLER = re.compile(
    r"之前(?:我)?收藏(?:过|的)?|(?:帮我|给我)(?:找找|查查|搜搜|找|查|搜)?(?:一下)?"
    r"|收藏夹(?:里|中)?|那(?:个|段|条)(?:视频|教程)|请问|记得|到底|来着|关于"
    r"|要不要|是不是|怎么(?:样)?|如何|怎样|什么|能不能|可不可以|几个|一些|一个|这个|大概"
)
_TOKEN = re.compile(r"[a-z]+[a-z0-9]*|[0-9]+|[\u3400-\u9fff]+")
_AI = re.compile(
    r"(?<![a-z])(?:ai|(?:sub[ -]?)?agents?)(?![a-z])|人工智能|智能体|大模型|(?<![a-z])llms?(?![a-z])"
)
_TEAM = re.compile(
    r"分工|分配|分派|分发|委派|分给|派活|派任务|协作|协同|协调|合作|配合|交互|一起干活|互相"
)
_SYNONYMS = (
    ("分配任务", r"分工|分配(?:工作|任务)?|委派|派活|派任务|分给|分发任务|拆给|分派"),
    ("协调工作", r"配合(?:干活)?|协作|协同|协调|合作|一起干活"),
    ("沟通协作", r"交互|协调|互相交流|通信|传(?:递)?消息"),
    (
        "配音",
        r"旁白|配音(?!效)|人声|语音(?:合成|生成|接口|[ ]*api)|文字转语音|朗读|文本转语音",
    ),
    ("动画", r"动效|动画|motion graphics"),
    ("剪辑", r"剪片|剪辑|剪视频|剪片子"),
    ("演示文稿", r"演示文稿|幻灯片|课件|(?<![a-z])ppt(?![a-z])"),
    ("三维", r"三维|3d|立体"),
    ("复用", r"重复(?:使)?用|反复(?:使)?用|复用"),
    ("发布", r"上线|部署|放到网上|发布"),
)
_GROUPS = [re.compile(r) for _, r in _SYNONYMS]


def concepts(text):
    text = text.casefold()
    found = {i for i, p in enumerate(_GROUPS) if p.search(text)}
    if _AI.search(text):
        found.add(-1)
    return frozenset(found)


def subject(query):
    """Remove only an anchored request to search, never negations or interior words."""
    topic = re.sub(
        r"^(?:麻烦你|请你?|能不能)?(?:帮我|给我|替我)?(?:查查?|搜搜?|找找?)(?:一下)?(?:我的|我)?(?:抖音)?收藏夹(?:里|中)?[，,。:：\s]*",
        "",
        query.strip(),
    )
    topic = re.sub(
        r"^我记得(?:我)?(?:以前|之前)?(?:收藏过|存过|看过|有)(?:一)?(?:个|条|段)(?:视频|教程)?(?:是)?(?:讲的是|讲|说|关于)",
        "",
        topic,
    )
    if topic != query.strip():
        topic = re.sub(r"(?:的(?:那个|那条)?(?:视频|教程)|[，,。:：\s])+$", "", topic)
    return topic.strip() if len(topic.strip()) >= 3 else query


def rewrite(query):
    """Rephrase actions, retaining qualifiers, named tools and other topics."""
    text = normalized(query)
    if not _AI.search(text) or not _TEAM.search(text):
        return None
    if re.search(r"人机交互|界面交互|用户交互|品牌合作|商务合作|广告合作", text):
        return None
    text = _AI.sub(" Agent ", text)
    text = re.sub(r"(?:几个|多个|几个不同的|不同的|好几个)\s*Agent", "Agent", text)
    text = re.sub(r"多\s*Agent", "Agent", text)
    for name, pattern in _SYNONYMS[:2]:
        text = re.sub(pattern, " " + name + " ", text)
    text = re.sub(
        r"Agent\s*(?:之间的?|间)?交互", "Agent 之间如何沟通、协调、分配任务", text
    )
    return " ".join(text.split())


def terms(text):
    for token in _TOKEN.findall(_FILLER.sub(" ", text)):
        if token.isascii():
            yield token
        else:
            for i in range(len(token) - 1):
                yield token[i : i + 2]


# A product or acronym is often the most useful clue in a Chinese query.
# Normalise separators but match a whole name, never a substring of another
# Latin word. Both "VS Code" and "VSCode" can appear in transcribed speech.
_NAME = re.compile(r"[a-z][a-z0-9]*(?:[ ._\-]+[a-z0-9]+)*")
_GENERIC = {
    "ai",
    "agent",
    "agents",
    "llm",
    "a",
    "and",
    "how",
    "to",
    "of",
    "aigc",
    "the",
    "or",
    "vs",
}


def names(text):
    for match in _NAME.finditer(text):
        name = re.sub(r"[^a-z0-9]", "", match[0])
        if 2 <= len(name) <= 40 and name not in _GENERIC:
            yield name


class Evidence:
    """Weigh a phrase by how many works mention it, not by subtitle count.

    Use integer posting lists rather than one set of strings per subtitle.
    A title can supply context, but cannot by itself prove a timed match.
    """

    def __init__(self, records):
        self.topics = defaultdict(set)
        self.labels = defaultdict(set)
        self.features = []
        self.names = defaultdict(lambda: array("I"))
        self.postings = defaultdict(lambda: array("I"))
        freq = Counter()
        last = {}
        # Rows are normally grouped by work. Support interleaved inputs as well.
        by_work = defaultdict(list)
        for i, p in enumerate(records):
            text = normalized(p.text)
            topics = concepts(text)
            self.features.append(topics)
            for name in set(names(text)):
                self.names[name].append(i)
            by_work[p.id].append(i)
            if p.label == "标题":
                self.topics[p.id].update(terms(text))
                self.labels[p.id].update(topics)
        for key, indexes in by_work.items():
            for i in indexes:
                for term in set(terms(normalized(records[i].text))):
                    self.postings[term].append(i)
                    if last.get(term) != key:
                        freq[term] += 1
                        last[term] = key
        self.weight = {
            t: min(6, math.log((len(by_work) + 1) / (n + 0.5))) for t, n in freq.items()
        }

    def prepare(self, query):
        query = normalized(query)
        keywords = {k for k in terms(query) if k in self.weight}
        total = max(sum(self.weight[k] for k in keywords), 1)
        lexical = defaultdict(float)
        for term in sorted(keywords):
            for i in self.postings[term]:
                lexical[i] += self.weight[term] / total
        context = {
            k: sum(self.weight[t] for t in keywords & title) / total
            for k, title in self.topics.items()
        }
        mentioned = [n for n in set(names(query)) if n in self.names]
        anchors = defaultdict(float)
        for n in mentioned:
            for i in self.names[n]:
                anchors[i] += 0.085 / len(mentioned)
        return lexical, context, concepts(query), anchors

    def boost(self, info, i, p):
        lexical, context, subjects, anchors = info
        score = lexical.get(i, 0)
        topics = self.features[i]
        shared = subjects & topics
        bonus = 0.075 * score
        if score and p.label != "标题":
            bonus += 0.045 * max(0, context.get(p.id, 0) - score)
        if len(subjects) > 1:
            # Require several aspects for a large boost. Mentioning AI alone
            # does not establish that a passage explains how to delegate.
            coverage = len(shared) / len(subjects)
            bonus += 0.11 * coverage**2
            linked = (subjects - shared).intersection(self.labels.get(p.id, ()))
            if shared:
                bonus += 0.05 * len(linked) / len(subjects)
            if p.label == "章节" and len(p.text) < 15 and coverage < 1:
                bonus -= 0.045
        elif shared and -1 not in shared:
            bonus += 0.04
        return bonus + anchors.get(i, 0)
