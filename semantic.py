"""Optional offline search. Seek targets must come from original timed cues."""

from __future__ import annotations

import difflib
import hashlib
import re
import sqlite3
import threading
import unicodedata
from dataclasses import dataclass

import setup_search
import relevance

DIM = 512


class Encoder:
    def __init__(self, directory):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=192)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 3
        options.inter_op_num_threads = 1
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        self.session = ort.InferenceSession(
            str(directory / "model_quantized.onnx"),
            sess_options=options,
            providers=["CPUExecutionProvider"],
        )

    def encode(self, texts):
        import numpy as np

        inputs = self.tokenizer.encode_batch(texts)
        args = {
            "input_ids": np.array([t.ids for t in inputs], dtype=np.int64),
            "attention_mask": np.array(
                [t.attention_mask for t in inputs], dtype=np.int64
            ),
            "token_type_ids": np.array([t.type_ids for t in inputs], dtype=np.int64),
        }
        cls = self.session.run(None, args)[0][:, 0, :]
        return cls / np.maximum(np.linalg.norm(cls, axis=1, keepdims=True), 1e-9)


@dataclass(frozen=True)
class Passage:
    id: str
    label: str
    text: str
    start: float | None = None
    end: float | None = None


def chunks(raw):
    text = " ".join(raw.split())
    for i in range(0, len(text), 120):
        yield text[i : i + 160]
        if i + 160 >= len(text):
            break


def passages(row):
    key = row["id"]
    times = row.get("times") or []
    for cue in row.get("screen") or []:
        for part in chunks(cue["text"]):
            yield Passage(key, "画面文字", part, cue["start"], cue["end"])
    for cue in row.get("chapters") or []:
        for part in chunks(cue["text"]):
            yield Passage(key, "章节", part, cue["start"], cue["end"])
    for start, end, text in windows(times):
        for part in chunks(text):
            yield Passage(key, "字幕", part, start, end)
    if not times:
        for part in chunks(row.get("transcript") or ""):
            yield Passage(key, "正文", part)
    for part in chunks((row.get("title") or "")[:160]):
        yield Passage(key, "标题", part)


def windows(times):
    # Index overlapping groups of short cues so phrases split over lines stay together.
    # Keep both endpoints or playback would stop after just the first line.
    i = 0
    while i < len(times):
        cue = times[i]
        lines = [cue["text"]]
        j = i + 1
        while j < len(times) and j - i < 16 and len("".join(lines)) < 62:
            nxt = times[j]
            if (
                nxt["start"] - times[j - 1]["end"] > 4
                or nxt["start"] - cue["start"] > 16
                or len(nxt["text"]) > 90
            ):
                break
            lines.append(nxt["text"])
            j += 1
        yield cue["start"], max(t["end"] for t in times[i:j]), " ".join(lines)
        if j == len(times):
            break
        i = (
            j
            if times[j]["start"] - times[j - 1]["end"] > 4
            else i + max(1, (j - i + 1) // 2)
        )


def vectors(directory, records, encoder, progress):
    """Cache only normalized vectors and content hashes, never queries or text."""
    import numpy as np

    keys = [hashlib.sha256(p.text.encode()).digest() for p in records]
    missing = dict(zip(keys, (p.text for p in records)))
    current = {}
    total = len(missing)
    db = sqlite3.connect(directory / "bge-v1.sqlite3")
    try:
        db.execute("CREATE TABLE IF NOT EXISTS vectors (k BLOB PRIMARY KEY, v BLOB)")
        stale = []
        for key, blob in db.execute("SELECT k,v FROM vectors"):
            if key not in missing:
                stale.append((key,))
            elif len(blob) == DIM * 4:
                vector = np.frombuffer(blob, dtype="<f4")
                if np.isfinite(vector).all():
                    current[key] = vector
                    del missing[key]
        db.executemany("DELETE FROM vectors WHERE k=?", stale)
        db.commit()
        progress(len(current), total)
        pending = sorted(missing, key=lambda k: len(missing[k]))
        for i in range(0, len(pending), 32):
            batch = pending[i : i + 32]
            result = encoder.encode([missing[k] for k in batch])
            if result.shape != (len(batch), DIM) or not np.isfinite(result).all():
                raise ValueError("模型输出格式错误")
            current.update(zip(batch, result))
            db.executemany(
                "INSERT OR REPLACE INTO vectors VALUES (?,?)",
                [(k, v.astype("<f4").tobytes()) for k, v in zip(batch, result)],
            )
            if i % 512 == 0:
                db.commit()
            progress(len(current), total)
        db.commit()
    finally:
        db.close()
    if not keys:
        return np.empty((0, DIM), dtype=np.float32)
    return np.stack([current[k] for k in keys])


def clean(text):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", text).casefold())


def overlap(query, pairs, text):
    """A small boost for matching phrases or several words in the same order."""
    if not query:
        return 0
    if query in text:
        return 1
    if not any(pair in text for pair in pairs):
        return 0
    blocks = difflib.SequenceMatcher(
        None, query, text, autojunk=False
    ).get_matching_blocks()[:-1]
    matched = sum(b.size for b in blocks)
    span = blocks[-1].b + blocks[-1].size - blocks[0].b
    return (matched / len(query)) ** 2 / (1 + 0.025 * (span - matched))


# Common bilingual terms found in subtitles. Always keep the original query
# and quote the source text verbatim. No alternative query is sent anywhere.
TERMS = (
    ("背景音乐", "bgm"),
    ("人工智能", "ai"),
    ("智能体", "agent"),
    ("工作流", "workflow"),
    ("大语言模型", "llm"),
    ("提示词", "prompt"),
    ("开源", "open source"),
    ("字幕", "subtitle"),
    ("文字识别", "ocr"),
    ("语音识别", "asr"),
    ("用户界面", "ui"),
    ("帧率", "fps"),
)


def alternative(query):
    for zh, en in TERMS:
        if zh in query:
            return query.replace(zh, " " + en + " ").strip(), zh, clean(en)
        pattern = r"(?<![a-z])" + en + r"s?(?![a-z])"
        if re.search(pattern, query, re.I):
            return re.sub(pattern, zh, query, flags=re.I), clean(en), zh
    return None


class Index:
    def __init__(self, records, matrix):
        self.records = records
        self.texts = [clean(p.text) for p in records]
        self.matrix = matrix
        self.evidence = relevance.Evidence(records)

    def find(
        self,
        query,
        allowed,
        vector,
        variant=None,
        variant_vector=None,
        paraphrase=None,
        *,
        timed_only=False,
    ):
        # Score the selected library before limiting. A rare author should never
        # be hidden just because other creators filled the first page.
        key = clean(query)
        if not key or not allowed:
            return []
        pairs = {key[i : i + 2] for i in range(len(key) - 1)}
        scores = self.matrix @ vector
        other = self.matrix @ variant_vector if variant else None
        expanded = self.matrix @ paraphrase if paraphrase is not None else None
        info = self.evidence.prepare(query)
        best = {}
        for i, (passage, text, similarity) in enumerate(
            zip(self.records, self.texts, scores)
        ):
            if passage.id not in allowed or (timed_only and passage.start is None):
                continue
            if (
                variant
                and variant[2] in text
                and (
                    not variant[2].isascii()
                    or re.search(
                        r"(?<![a-z])" + re.escape(variant[2]) + r"s?(?![a-z])",
                        relevance.normalized(passage.text),
                    )
                )
            ):
                similarity = max(similarity, other[i] - 0.035)
                text = text.replace(variant[2], variant[1])
            if expanded is not None:
                similarity = max(similarity, expanded[i] - 0.022)
            if similarity < 0.32 and key not in text:
                continue
            phrase = overlap(key, pairs, text)
            # Action rewrites already supply extra context. For other questions
            # retain more evidence from multi-word matches in the original order.
            weight = 0.105 if expanded is not None else 0.2
            score = float(similarity) + (0.32 if phrase == 1 else weight * phrase)
            if score < 0.45:
                continue
            score += self.evidence.boost(info, i, passage)
            if passage.label == "标题":
                score -= 0.09
            elif passage.label == "正文":
                score -= 0.018
            if score >= 0.45 and (
                passage.id not in best or score > best[passage.id][0]
            ):
                best[passage.id] = (score, passage)
        # Dense retrieval returns nearest neighbours even for unrelated queries.
        # Keep literal phrases; otherwise do not show a page of weak guesses.
        strongest = max((score for score, _ in best.values()), default=0)
        if strongest < 0.58 and not any(key in clean(p.text) for _, p in best.values()):
            return []
        if (
            re.fullmatch(r"[a-z0-9]+", key)
            and re.search(r"[a-z]", key)
            and re.search(r"[0-9]", key)
            and strongest < 0.7
        ):
            best = {k: v for k, v in best.items() if key in clean(v[1].text)}
        ranked = sorted(best.values(), key=lambda pair: -pair[0])[:30]
        return [
            dict(
                id=p.id,
                label=p.label,
                excerpt=p.text,
                start=p.start,
                end=p.end,
                score=round(score, 5),
                mark=None,
            )
            for score, p in ranked
            if score >= ranked[0][0] - 0.24
        ]


class Engine:
    """One background builder per library. Never lock user edits during inference."""

    def __init__(self):
        self._lock = threading.Lock()
        self._inference = threading.Lock()
        self._worker = None
        self._encoder = None
        self._index = self._rows = None
        self._done = self._total = 0
        self._state = "off"
        self._stop = threading.Event()

    def _progress(self, done, total):
        if self._stop.is_set():
            raise InterruptedError()
        with self._lock:
            self._done, self._total = done, total

    def _build(self, directory, rows):
        try:
            if self._encoder is None:
                path = setup_search.model_path()
                if not setup_search.valid_model(path):
                    raise ValueError("模型校验失败")
                self._encoder = Encoder(path)
            records = [p for row in rows for p in passages(row)]
            with self._inference:
                matrix = vectors(directory, records, self._encoder, self._progress)
            index = Index(records, matrix)
            with self._lock:
                self._index, self._rows, self._state = index, rows, "ready"
        except Exception:
            # Do not put library text, local paths or model errors in an HTTP response.
            with self._lock:
                self._state = "error"

    def prepare(self, directory, rows):
        """Start a local build without running a dummy search or downloading a model."""
        with self._lock:
            return self._prepare(directory, rows)

    def _prepare(self, directory, rows):
        if self._stop.is_set():
            return dict(state="off", done=0, total=0, hits=[])
        if self._rows is not rows and self._state != "building":
            if self._state == "error":
                # Report a failed build once. An explicit retry can start a new one.
                self._state = "off"
                return dict(state="error", done=0, total=0, hits=[])
            if self._encoder is None and not setup_search.model_path().is_dir():
                return dict(state="off", done=0, total=0, hits=[])
            self._state = "building"
            self._done = self._total = 0
            self._worker = threading.Thread(
                target=self._build,
                args=(directory, rows),
                name="local-search",
                daemon=True,
            )
            self._worker.start()
        return dict(state=self._state, done=self._done, total=self._total, hits=[])

    def search(self, directory, rows, query, ids, *, timed_only=False):
        with self._lock:
            result = self._prepare(directory, rows)
            if result["state"] != "ready":
                return result
            index = self._index
        try:
            query = relevance.subject(query)
            variant = alternative(query)
            reform = relevance.rewrite(query)
            with self._inference:
                vector = self._encoder.encode([query])[0]
                extra = self._encoder.encode([variant[0]])[0] if variant else None
                paraphrase = self._encoder.encode([reform])[0] if reform else None
            result["hits"] = index.find(
                query,
                set(ids),
                vector,
                variant,
                extra,
                paraphrase,
                timed_only=timed_only,
            )
        except Exception:
            result["state"] = "error"
        return result

    def close(self):
        self._stop.set()
        if self._worker:
            self._worker.join()
