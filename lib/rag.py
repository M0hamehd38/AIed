"""Retrieval for the assistant's knowledge layer (RAG), in plain Python: no model, no network, no new dependency.

- `normalize` folds the usual Persian/Arabic spelling variants and digits so «كتاب»، «کتاب» and «کتاب‌ها» meet.
- `split` cuts a document into overlapping passages of a few sentences.
- `Index` ranks passages for a question with BM25 (the classic keyword-relevance formula).
- `contains` and `numbers` let the caller check a model's answer against the passages it cites.
"""
import math
import re
from collections import Counter

_CHARS = str.maketrans({
    'ي': 'ی', 'ى': 'ی', 'ئ': 'ی', 'ك': 'ک', 'ة': 'ه', 'ۀ': 'ه', 'أ': 'ا', 'إ': 'ا', 'آ': 'ا', 'ؤ': 'و',
    '۰': '0', '۱': '1', '۲': '2', '۳': '3', '۴': '4', '۵': '5', '۶': '6', '۷': '7', '۸': '8', '۹': '9',
    '٠': '0', '١': '1', '٢': '2', '٣': '3', '٤': '4', '٥': '5', '٦': '6', '٧': '7', '٨': '8', '٩': '9',
    '٫': '.', '٬': ',', '‌': ' ', '‍': '', '‏': '', '‎': '', 'ـ': '',
})
_DIACRITICS = re.compile('[ً-ٰٟ]')
_WORD = re.compile(r'[^\W_]+(?:\.\d+)?')

STOPWORDS = set('''
و در به از که این آن را با برای تا یا هم اما اگر چه چرا چون پس نیز بر بی هر همه هیچ چند چطور چگونه کدام کجا کی
است هست نیست بود شد شود می نمی ها های ای ایم اید اند ام ی یک دو سه کرد کند کنند کنید کردن شده باشد باید
ما من تو او شما آنها ایشان خود خیلی بسیار دیگر همین همان روی زیر درباره مورد بین چیست کیست چی را،
the a an of to in on for and or is are was be what which how why who
'''.split())
_SUFFIXES = ('هایی', 'های', 'ها', 'ترین', 'تر')


def normalize(text):
    """Lower-cased text with Persian/Arabic variants, digits and joiners folded, diacritics removed."""
    return _DIACRITICS.sub('', (text or '').translate(_CHARS)).lower()


def _stem(w):
    for s in _SUFFIXES:
        if len(w) > len(s) + 2 and w.endswith(s):
            return w[:-len(s)]
    return w


def tokens(text):
    """Content words of a text, normalized and lightly stemmed; stopwords dropped."""
    return [_stem(w) for w in _WORD.findall(normalize(text)) if w not in STOPWORDS and (len(w) > 1 or w.isdigit())]


def split(text, size=700, overlap=150):
    """Passages of about `size` characters, cut at paragraph or sentence ends, each overlapping the one before."""
    text = re.sub(r'[ \t]+', ' ', (text or '').replace('\r', '')).strip()
    pieces = []
    for para in re.split(r'\n\s*\n', text):
        para = ' '.join(para.split())
        if para:
            pieces += [s for s in re.split(r'(?<=[.!?؟۔])\s+', para) if s]
    out, cur = [], ''
    for s in pieces:
        while len(s) > size:                       # one very long sentence: cut it on a space
            cut = s.rfind(' ', 0, size)
            cut = cut if cut > size // 2 else size
            pieces_head, s = s[:cut].strip(), s[cut:].strip()
            if cur:
                out.append(cur)
                cur = ''
            out.append(pieces_head)
        if cur and len(cur) + 1 + len(s) > size:
            out.append(cur)
            tail = cur[-overlap:]
            cur = (tail[tail.find(' ') + 1:] + ' ' + s) if overlap and ' ' in tail else s
        else:
            cur = f'{cur} {s}'.strip()
    if cur:
        out.append(cur)
    return out


class Index:
    """BM25 over a small set of passages, built in memory per question (a course has hundreds, not millions)."""
    k1, b = 1.5, 0.75

    def __init__(self, passages):
        """passages: iterable of (id, text)."""
        self.items = [(pid, Counter(tokens(text))) for pid, text in passages]
        self.n = len(self.items)
        self.avg = (sum(sum(c.values()) for _, c in self.items) / self.n) if self.n else 0
        self.df = Counter(t for _, c in self.items for t in c)

    def search(self, question, k=5, min_score=0.0):
        """[(id, score, matched_terms)] best first; only passages sharing at least one content word with the question.
        (A score threshold alone would fail on a small course: with one passage every IDF is tiny.)"""
        q = set(tokens(question))
        if not q or not self.n:
            return []
        ranked = []
        for pid, c in self.items:
            matched = q & c.keys()
            if not matched:
                continue
            length = sum(c.values())
            score = 0.0
            for t in matched:
                idf = math.log(1 + (self.n - self.df[t] + 0.5) / (self.df[t] + 0.5))
                tf = c[t]
                score += idf * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * length / (self.avg or 1)))
            if score >= min_score:
                ranked.append((pid, round(score, 3), sorted(matched)))
        ranked.sort(key=lambda r: -r[1])
        return ranked[:k]


def plain(text):
    return ' '.join(re.sub(r'[\W_]+', ' ', normalize(text)).split())


def contains(source, quote, minimum=8):
    """True when `quote` appears word for word in `source` (spelling, punctuation and spacing aside)."""
    q = plain(quote)
    return len(q) >= minimum and q in plain(source)


_LIST_MARK = re.compile(r'^\s*\d+\s*[.)\-–]\s+', re.M)


def numbers(text):
    """The numbers written in a text (Persian or Latin digits), ignoring list markers such as «1.» at line starts."""
    return set(re.findall(r'\d+(?:\.\d+)?', _LIST_MARK.sub('', normalize(text))))
