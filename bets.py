"""Ticket expansion. Inputs are position groups; returns canonical individual bets."""
from itertools import combinations, product, permutations

TYPES = {'単勝': (1, False), '複勝': (1, False), '枠連': (2, False), '馬連': (2, False), 'ワイド': (2, False), '馬単': (2, True), '3連複': (3, False), '3連単': (3, True)}
MODES = ('通常', 'BOX', '流し', 'フォーメーション')

def expand(kind, mode, groups):
    if kind not in TYPES or mode not in MODES: raise ValueError('券種または方式が不正です')
    n, ordered = TYPES[kind]
    if not isinstance(groups, list) or not groups: raise ValueError('馬番を入力してください')
    limit = 8 if kind == '枠連' else 18
    for g in groups:
        if not isinstance(g, list) or not g or any(type(x) is not int or x < 1 or x > limit for x in g) or len(set(g)) != len(g):
            raise ValueError('番号は範囲内の重複しない整数で入力してください')
    # Same-frame 枠連 is valid, but only via a normal or formation selection.
    if mode == '通常':
        if len(groups) != n or any(len(g) != 1 for g in groups): raise ValueError('通常は各欄に番号を1つずつ入力してください')
        rows = [tuple(g[0] for g in groups)]
    elif mode == 'BOX':
        if len(groups) != 1 or len(groups[0]) < n: raise ValueError('BOXは必要数以上を1欄に入力してください')
        rows = list(permutations(groups[0], n) if ordered else combinations(groups[0], n))
    elif mode == '流し':
        if n == 1 or len(groups) != 2 or len(groups[0]) != 1 or len(groups[1]) < n-1: raise ValueError('流しは軸1つと相手を入力してください')
        if groups[0][0] in groups[1]: raise ValueError('軸と相手は重複できません')
        rows = [(groups[0][0], *x) for x in (permutations(groups[1], n-1) if ordered else combinations(groups[1], n-1))]
    else:
        if len(groups) != n: raise ValueError('フォーメーションの欄数が違います')
        rows = list(product(*groups))
    valid = [r if ordered else tuple(sorted(r)) for r in rows if len(set(r)) == n or (kind == '枠連' and len(r) == 2)]
    if not valid: raise ValueError('有効な組合せがありません')
    return sorted(set(valid))

def settle(combos, results, stake):
    """results maps canonical combination to {'status': hit/refund, 'amount': yen/100}."""
    items = []
    for c in combos:
        key = '-'.join(map(str, c)); entry = results.get(key)
        status = entry['status'] if entry else 'miss'
        amount = entry['amount'] if entry else 0
        items.append({'combination': key, 'status': status, 'per100': amount, 'personal': None if stake is None else amount * stake // 100})
    return items
