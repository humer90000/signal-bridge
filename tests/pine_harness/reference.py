# the same rules written a second time in python, to compare with what the pine file does.
# ties="left": equal lows are fine on the left side of a pivot, not on the right
def rsi(c, n):
    out = [None] * len(c)
    up = [max(c[i] - c[i-1], 0) for i in range(1, len(c))]
    dn = [max(c[i-1] - c[i], 0) for i in range(1, len(c))]
    if len(up) < n: return out
    a, b = sum(up[:n]) / n, sum(dn[:n]) / n
    for i in range(n, len(c)):
        if i > n:
            a = (a * (n-1) + up[i-1]) / n; b = (b * (n-1) + dn[i-1]) / n
        out[i] = 100 if b == 0 else 100 - 100 / (1 + a / b)
    return out

def obv(c, v):
    out = [0.0]
    for i in range(1, len(c)):
        out.append(out[-1] + (v[i] if c[i] > c[i-1] else -v[i] if c[i] < c[i-1] else 0))
    return out

def pivot(x, i, left, right, low, ties):
    # candle i is judged after `right` more candles
    j = i - right
    if j - left < 0: return False
    sgn = 1 if low else -1
    v = x[j] * sgn
    lft = [x[k] * sgn for k in range(j-left, j)]
    rgt = [x[k] * sgn for k in range(j+1, i+1)]
    if ties == "left":  return all(v <= y for y in lft) and all(v < y for y in rgt)
    if ties == "right": return all(v < y for y in lft) and all(v <= y for y in rgt)
    if ties == "both":  return all(v <= y for y in lft) and all(v <= y for y in rgt)
    return all(v < y for y in lft) and all(v < y for y in rgt)

def signals(bars, ties="left", rsi_len=14, left=5, right=3, min_gap=5, max_gap=60):
    c = [b["close"] for b in bars]; lo = [b["low"] for b in bars]; hi = [b["high"] for b in bars]
    r = rsi(c, rsi_len); o = obv(c, [b["volume"] for b in bars])
    res = {k: [] for k in ("buy", "sell", "rsiBull", "obvBull", "rsiBear", "obvBear")}
    prev = {True: None, False: None}
    for i in range(len(bars)):
        found = {}
        for low in (True, False):
            x = lo if low else hi
            if not pivot(x, i, left, right, low, ties): continue
            j = i - right
            cur = (x[j], r[j], o[j], j)
            p = prev[low]
            if p and min_gap <= j - p[3] <= max_gap and (cur[0] < p[0] if low else cur[0] > p[0]) and cur[1] is not None and p[1] is not None:
                rd = cur[1] > p[1] if low else cur[1] < p[1]
                od = cur[2] > p[2] if low else cur[2] < p[2]
                tag = "Bull" if low else "Bear"
                if rd and od: found[low] = True
                elif rd: res["rsi" + tag].append(i)
                elif od: res["obv" + tag].append(i)
            prev[low] = cur
        if found.get(True) and not found.get(False): res["buy"].append(i)
        if found.get(False) and not found.get(True): res["sell"].append(i)
    return res
