"""Resolve explicit selections only against current server-held cards."""
import re
import unicodedata

DIGITS = dict(zip("zero one two three four five six seven eight nine".split(), "0123456789"))
DIGITS.update({"oh": "0", "o": "0"})
WORDS = dict(zip("ay bee cee dee ee ef gee aitch eye jay kay el em en pee cue ar ess tee you vee doubleyou ex why zee zed".split(),
                 "a b c d e f g h i j k l m n p q r s t u v w x y z z".split()))

def normalize(text):
    text = unicodedata.normalize('NFKC', str(text)).casefold()
    return ' '.join(re.findall(r'[a-z0-9]+', text))

def code_forms(code):
    base = normalize(code).replace(' ', '')
    forms = {base, normalize(code)}
    parts = re.findall(r'[a-z]+|[0-9]+', base)
    if parts:
        forms.add(' '.join(parts))
        words = {v:k for k,v in DIGITS.items() if k not in {'oh','o'}}
        letters = {v:k for k,v in WORDS.items()}
        for zero in ('zero', 'oh', 'o'):
            forms.add(' '.join((zero if c == '0' else words[c]) if c.isdigit()
                               else letters.get(c,c) for c in base))
        forms.add(' '.join(base))
        forms.add(' '.join((('zero' if c == '0' else words[c]) if c.isdigit() else c) for c in base))
        # A recognizer often mixes letters, digits and spoken numbers.
    return forms

def canonical(text):
    tokens = normalize(text).split()
    return ''.join(DIGITS.get(t, WORDS.get(t, t)) for t in tokens)

def slot_key(text):
    """Normalize spoken letters and numbers without substituting different letters."""
    tokens=normalize(text).split()
    expansions={"eevee":"ev","evo":"ev0","vee":"v"}
    joined=''.join(expansions.get(t, DIGITS.get(t, WORDS.get(t,t))) for t in tokens)
    match=re.fullmatch(r'([a-z]+)([0-9]+)',joined)
    if match:
        return match.group(1)+str(int(match.group(2)))
    return joined


def rank_reference(text):
    return re.fullmatch(
        r"(?:which(?: one| option)? is |(?:take |choose |select |show me )?(?:the )?)"
        r"(closest|nearest|cheapest|cheaper|least expensive|lowest price)(?: (?:one|option|facility))?",
        normalize(text),
    )


def ranked_matches(rows, criterion):
    candidates = []
    for row in rows:
        if criterion in {'closest', 'nearest'}:
            metric = row.get('distance_meters')
        else:
            price = row.get('price_estimate') or {}
            metric = price.get('estimated_total_minor') if (
                price.get('freshness') == 'FRESH' and price.get('currency') == 'INR'
            ) else None
        if type(metric) in (int, float) and 0 <= metric < float('inf'):
            candidates.append((metric, row))
    best = min((metric for metric, _ in candidates), default=None)
    return [row for metric, row in candidates if metric == best]


def match_selection(text, status, facilities, slots):
    phrase = normalize(text)
    phrase = re.sub(r'^(?:please )?(?:(?:i ll|i will) take|show(?: me)?(?: available)? slots (?:at|for|in)|(?:choose|select|book|take|show)(?: me)?)\s+', '', phrase)
    phrase = re.sub(r'^(?:the )?(?:facility|slot|parking facility)\s+', '', phrase)
    if not phrase:
        return None
    matches = set()
    if facilities and (rank := rank_reference(text)) and not phrase.startswith('which '):
        winners = ranked_matches(facilities, rank[1])
        return ('select_facility', winners[0]['parking_id']) if len(winners) == 1 else None
    if status == 'SLOTS_AVAILABLE' and re.fullmatch(r'(?:the )?first basement (?:slot|space)', phrase):
        first = next((row['slot_code'] for row in slots
                      if re.match(r'^B[0-9]+-', row.get('slot_code') or '', re.I)), None)
        return ('select_slot', first) if first else None
    if status == 'SLOTS_AVAILABLE' and len(slots)==1:
        # An explicit request for the only slot prepares a review, never a hold.
        if re.fullmatch(r'(?:please )?(?:book|take|choose|select|reserve) (?:the )?(?:only |available )?slot(?: available)?', normalize(text)):
            code=slots[0].get('slot_code')
            if isinstance(code,str):
                return 'select_slot',code
    if status in {'AWAITING_SELECTION', 'SLOTS_AVAILABLE'}:
        for f in facilities:
            pid = f.get('parking_id')
            if not isinstance(pid, str):
                continue
            name = normalize(f.get('name') or '')
            stem = re.sub(r' (?:parking facility|parking|car park)$', '', name)
            names = {name, stem, stem+' park', stem+' parking'} - {''}
            area = re.fullmatch(r'(?:the )?(?:one (?:near|in|at) |facility (?:near|in|at) )?([a-z]+(?: [a-z]+){0,4}?)(?: one)?', phrase)
            alias = area[1] if area else ''
            labels = (name, normalize(f.get('address') or ''))
            area_match = bool(alias and alias not in {'first', 'second', 'third', 'ev', 'parking', 'one'}
                              and any(re.search(r'\b'+re.escape(alias)+r'\b', label) for label in labels))
            if area_match or phrase in names or any(canonical(phrase) == canonical(x) for x in code_forms(pid)):
                matches.add(('select_facility', pid))
    if status == 'SLOTS_AVAILABLE':
        # A spoken prefix can identify a single displayed code (e.g. EV).
        # Only prepare a preview; the signed hold still needs approval.
        prefix=normalize(phrase)
        if re.fullmatch(r'[a-z]{2,4}',prefix):
            candidates=[s.get('slot_code') for s in slots if not matches and isinstance(s.get('slot_code'),str)
                        and normalize(s['slot_code']).replace(' ','').startswith(prefix)]
            if len(candidates)==1:
                return 'select_slot',candidates[0]
        for s in slots:
            code = s.get('slot_code')
            if isinstance(code, str) and (slot_key(phrase)==slot_key(code) or any(canonical(phrase) == canonical(x) for x in code_forms(code))):
                matches.add(('select_slot', code))
    # Ambiguity never selects a card. Selection only prepares a preview.
    return next(iter(matches)) if len(matches) == 1 else None
