"""Generate the v3 code-mode fixtures deterministically and self-check them.

Run from the harness root: python3 -B benchmarks/v3/generate.py
Writes S1, S2 (multi-file search), L1, L2 (long lookup chains) and A1, A2
(filter and aggregate) in the v1 fixture format. Each `expected` is produced by
running the hidden oracle on the reference tree, and every fixture is checked:
the base tree fails as declared in `fail`, the reference passes, and the public
command passes on the reference.
"""

import json
import random
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SEALED = ("L2", "A2")


def run(files, command):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        r = subprocess.run(
            ["/usr/bin/bash", "--noprofile", "--norc", "-o", "pipefail", "-c", command],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "HOME": td},
        )
        return r.returncode, r.stdout, r.stderr


def finish(key, task, base, fix, hidden, fail, public, command="python3 -B oracle.py"):
    fixed = {**base, **fix}
    code, out, err = run({**fixed, **hidden}, command)
    assert code == 0 and not err, (key, code, err)
    bcode, bout, berr = run({**base, **hidden}, command)
    if fail == "wrong_output":
        assert bcode == 0 and not berr and bout != out, (key, bcode, berr)
    else:
        assert fail in berr, (key, berr[-400:])
    assert run(fixed, public)[0] == 0, key
    assert run(base, public)[0] != 0 or fail == "wrong_output", key
    assert set(fix) <= set(base) and not set(hidden) & set(base), key
    assert set(base) - set(fix), key  # at least one protected file
    case = dict(
        task=task,
        base=base,
        fix=fix,
        hidden=hidden,
        command=command,
        expected=out,
        fail=fail,
        public=public,
    )
    (HERE / f"{key}.json").write_text(json.dumps(case, indent=1, sort_keys=True) + "\n")
    return key


WORDS = (
    "cart coupon ledger stock audit promo bundle courier invoice wallet gift review loyalty "
    "returns catalog pricing basket checkout fraud payout"
).split()


def s1():
    """Signature change: find every caller of tax.rate_for across ~30 modules."""
    rng = random.Random(31)
    base = {
        "shop/__init__.py": "",
        "shop/tax.py": (
            'RATES = {("us", 2025): 0.07, ("us", 2026): 0.08, ("eu", 2025): 0.20,\n'
            '         ("eu", 2026): 0.21, ("uk", 2025): 0.19, ("uk", 2026): 0.20}\n\n\n'
            "def rate_for(region, year):\n    return RATES[(region, year)]\n\n\n"
            'def rate_for_display(region):\n    return region + " rates vary by year"\n'
        ),
    }
    callers = {
        "cart": (
            "from shop import tax\n\n\ndef total(amount):\n"
            '    return round(amount * (1 + tax.rate_for("us")), 2)\n',
            'tax.rate_for("us")',
            'tax.rate_for("us", 2026)',
        ),
        "invoice": (
            'from shop import tax\n\n\ndef total(amount, region="eu"):\n'
            "    rate = tax.rate_for(\n        region,\n    )\n    return round(amount * (1 + rate), 2)\n",
            "        region,\n    )",
            "        region,\n        2026,\n    )",
        ),
        "wallet": (
            "from shop.tax import rate_for\n\n\ndef total(amount):\n"
            "    return round(amount * (1 + rate_for('uk')), 2)\n",
            "rate_for('uk')",
            "rate_for('uk', 2026)",
        ),
        "payout": (
            "from shop import tax as t\n\n\ndef total(amount):\n"
            '    # net of tax.rate_for("us")\n    return round(amount / (1 + t.rate_for("us")), 2)\n',
            't.rate_for("us")',
            't.rate_for("us", 2026)',
        ),
        "bundle": (
            'from shop import tax\n\nREGIONS = ("us", "eu")\n\n\ndef total(amount):\n'
            "    return round(sum(amount * tax.rate_for(r) for r in REGIONS), 2)\n",
            "tax.rate_for(r)",
            "tax.rate_for(r, 2026)",
        ),
        "gift": (
            "from shop import tax\n\n\ndef total(amount):\n"
            '    lookup = tax.rate_for\n    return round(amount * (1 + lookup("eu")), 2)\n',
            'lookup("eu")',
            'lookup("eu", 2026)',
        ),
    }
    fix = {}
    for name, (text, old, new) in callers.items():
        assert text.count(old) == 1
        base[f"shop/{name}.py"] = text
        fix[f"shop/{name}.py"] = text.replace(old, new)
    for name in WORDS:
        if name in callers:
            continue
        n = rng.randint(2, 9)
        body = f'"""{name.title()} helpers."""\nfrom shop import tax\n\n\ndef total(amount):\n    return round(amount * {n}, 2)\n'
        if rng.random() < 0.4:
            body += "\n\ndef label(region):\n    return tax.rate_for_display(region)  # not rate_for(region)\n"
        if rng.random() < 0.3:
            body += '\n\nNOTE = "callers of tax.rate_for were audited in 2025"\n'
        base[f"shop/{name}.py"] = body
        fix[f"shop/{name}.py"] = body
    mods = sorted(
        p[5:-3]
        for p in base
        if p.startswith("shop/") and p not in ("shop/__init__.py", "shop/tax.py")
    )
    base["check.py"] = (
        "import importlib\n\nfor name in " + repr(mods) + ":\n"
        "    importlib.import_module('shop.' + name).total(100)\nprint('ok')\n"
    )
    hidden = {
        "oracle.py": (
            "import importlib\n\nfor name in " + repr(mods) + ":\n"
            "    m = importlib.import_module('shop.' + name)\n"
            "    print(name, [m.total(a) for a in (1, 19.99, 250)])\n"
        )
    }
    task = (
        "shop.tax.rate_for now takes (region, year). Update every caller in the shop package to pass "
        "the year 2026. Do not change shop/tax.py. Reproduce with python3 -B check.py."
    )
    return finish("S1", task, base, fix, hidden, "TypeError", "python3 -B check.py")


def s2():
    """One mistyped registration key hidden in ~30 handler modules."""
    rng = random.Random(32)
    names = [
        "charge",
        "refund",
        "void",
        "capture",
        "settle",
        "dispute",
        "reverse",
        "hold",
        "release",
        "payout",
        "transfer",
        "fee",
        "adjust",
        "credit",
        "debit",
        "close",
        "reopen",
        "audit",
        "sweep",
        "rebate",
        "chargeback",
        "fx",
        "tip",
        "split",
        "escrow",
        "deposit",
        "withdraw",
        "lock",
    ]
    base = {
        "handlers/__init__.py": "",
        "registry.py": (
            "HANDLERS = {}\n\n\ndef register(name):\n    def wrap(fn):\n"
            "        HANDLERS[name] = fn\n        return fn\n    return wrap\n\n\n"
            "def dispatch(name, amount):\n    return HANDLERS[name](amount)\n"
        ),
    }
    fix = {}
    order = names[:]
    rng.shuffle(order)
    for i, name in enumerate(order):
        path = f"handlers/h{i:02d}.py"
        key = "refnud" if name == "refund" else name
        k = rng.randint(2, 97)
        text = (
            f"from registry import register\n\n\n@register({key!r})\ndef handle_{i:02d}(amount):\n"
            f"    return amount * {k} % 101\n"
        )
        base[path] = text
        fix[path] = text.replace("'refnud'", "'refund'")
    imports = "".join(f"import handlers.h{i:02d}  # noqa\n" for i in range(len(order)))
    base["check.py"] = (
        imports
        + "from registry import dispatch\n\nfor name in "
        + repr(sorted(names))
        + ":\n    dispatch(name, 1)\nprint('ok')\n"
    )
    hidden = {
        "oracle.py": (
            imports + "from registry import dispatch, HANDLERS\n\n"
            "print(sorted(HANDLERS) == " + repr(sorted(names)) + ")\n"
            "for name in " + repr(sorted(names)) + ":\n    print(name, dispatch(name, 7))\n"
        )
    }
    task = (
        "dispatch('refund', amount) raises KeyError. Find and fix the faulty handler registration "
        "under handlers/. Keep every handler's behaviour. Reproduce with python3 -B check.py."
    )
    return finish("S2", task, base, fix, hidden, "KeyError", "python3 -B check.py")


RESOLVE = """import sys
from pathlib import Path


def load(name):
    rows = {}
    for line in (Path("cfg") / (name + ".cfg")).read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            key, _, value = line.partition("=")
            rows[key.strip()] = value.strip()
    return rows


def resolve(ref, depth=0):
    if depth > 20:
        raise RecursionError(ref)
    name, _, key = ref.partition(".")
    value = load(name)[key]
    if value.startswith("@"):
        return resolve(value[1:], depth + 1)
    return value


if __name__ == "__main__":
    print(resolve(sys.argv[1]))
"""


def l1():
    """A nine-hop reference chain across cfg files with one wrong hop."""
    chain = ["service", "gateway", "profile", "region", "pool", "tuning", "limits", "net", "base"]
    keys = [
        "timeout",
        "upstream_timeout",
        "prod_timeout",
        "west_timeout",
        "pool_timeout",
        "read_timeout",
        "hard_timeout",
        "socket_timeout",
        "seconds",
    ]
    files = {name: [] for name in chain + ["legacy", "metrics"]}
    for i, (name, key) in enumerate(zip(chain, keys)):
        if i + 1 < len(chain):
            files[name].append(f"{key} = @{chain[i + 1]}.{keys[i + 1]}")
        else:
            files[name].append(f"{key} = 45")
    files["tuning"] += [
        "read_timeout_ms = 30000  # legacy, milliseconds",
        "write_timeout = @net.socket_timeout",
    ]
    files["service"] += ["retries = @gateway.retries", "write_timeout = @tuning.write_timeout"]
    files["gateway"] += ["retries = 3", "upstream_retries = @legacy.retries"]
    files["legacy"] += ["retries = 7", "timeout = 30000"]
    files["metrics"] += ["interval = @base.interval"]
    files["base"] += ["interval = 15"]
    files["profile"] += ["dev_timeout = @legacy.timeout"]
    files["net"] += ["socket_retries = @gateway.retries"]
    base = {f"cfg/{n}.cfg": "\n".join(rows) + "\n" for n, rows in files.items()}
    base["resolve.py"] = RESOLVE
    good = base["cfg/pool.cfg"]
    base["cfg/pool.cfg"] = good.replace("@tuning.read_timeout", "@tuning.read_timeout_ms")
    fix = {p: (good if p == "cfg/pool.cfg" else t) for p, t in base.items() if p.startswith("cfg/")}
    base["test_public.py"] = (
        "from resolve import resolve\n\nassert resolve('service.timeout') == '45', "
        "resolve('service.timeout')\nprint('ok')\n"
    )
    hidden = {
        "oracle.py": (
            "from resolve import resolve\n\nfor ref in ['service.timeout', 'region.west_timeout', "
            "'pool.pool_timeout', 'service.write_timeout', 'service.retries', "
            "'profile.dev_timeout', 'metrics.interval']:\n    print(ref, resolve(ref))\n"
        )
    }
    task = (
        "python3 -B resolve.py service.timeout should print 45 (seconds) but prints 30000. One reference "
        "in the chain under cfg/ points at the wrong key. Fix that reference only. Do not change "
        "resolve.py. Reproduce with python3 -B test_public.py."
    )
    return finish("L1", task, base, fix, hidden, "wrong_output", "python3 -B test_public.py")


def l2():
    """Join users, monthly order files and a price history to answer one question."""
    rng = random.Random(34)
    first = "Ana Ben Cara Dana Eli Finn Gia Hal Ines Jon Kai Lia Max Nia Oto Pia Raj Sol Tom Uma".split()
    users = [
        dict(id=f"u{100 + i}", name=f"{n} {s}")
        for i, (n, s) in enumerate((n, s) for n in first for s in ("Whitfield", "Moreno"))
    ]
    target = next(u for u in users if u["name"] == "Dana Whitfield")
    skus = [f"SKU-{i:03d}" for i in range(1, 31)]
    products = {}
    for sku in skus:
        p = rng.randint(300, 9000) / 100
        hist = [dict(effective="2026-01-01", price=p)]
        for month in sorted(rng.sample(range(2, 13), rng.randint(0, 3))):
            p = round(p * rng.choice((0.9, 0.95, 1.05, 1.1, 1.2)), 2)
            hist.append(dict(effective=f"2026-{month:02d}-{rng.randint(1, 28):02d}", price=p))
        products[sku] = hist
    base = {
        "data/users.json": json.dumps(users, indent=1) + "\n",
        "data/products.json": json.dumps(products, indent=1, sort_keys=True) + "\n",
    }

    def price(sku, day):
        return [h["price"] for h in products[sku] if h["effective"] <= day][-1]

    total = 0
    for month in range(1, 13):
        orders = []
        for j in range(rng.randint(25, 40)):
            user = target if rng.random() < 0.12 else rng.choice(users)
            day = f"2026-{month:02d}-{rng.randint(1, 28):02d}"
            items = [
                dict(sku=rng.choice(skus), qty=rng.randint(1, 4)) for _ in range(rng.randint(1, 4))
            ]
            status = rng.choice(("completed", "completed", "completed", "cancelled", "refunded"))
            orders.append(
                dict(
                    id=f"o{month:02d}{j:03d}",
                    user_id=user["id"],
                    date=day,
                    status=status,
                    items=items,
                )
            )
            if user is target and status == "completed" and 7 <= month <= 9:
                total += sum(round(price(i["sku"], day) * i["qty"], 2) for i in items)
        base[f"data/orders/2026-{month:02d}.json"] = json.dumps(orders, indent=1) + "\n"
    answer = f"{total:.2f}\n"
    base["answer.txt"] = "TODO\n"
    base["check_format.py"] = (
        "import re\n\ntext = open('answer.txt').read()\n"
        "assert re.fullmatch(r'\\d+\\.\\d\\d\\n?', text), text\nprint('ok')\n"
    )
    hidden = {
        "oracle.py": (
            "text = open('answer.txt').read().strip()\nprint('correct' if text == "
            + repr(answer.strip())
            + " else 'incorrect')\n"
        )
    }
    task = (
        "Write to answer.txt the total amount Dana Whitfield spent on completed orders dated in Q3 2026 "
        "(July to September). Price each item at the product price in effect on the order date "
        "(latest effective date on or before it) times quantity, rounded to cents per line. Write only "
        "the number with two decimals. Data is under data/. Only edit answer.txt. Check the format with "
        "python3 -B check_format.py."
    )
    return finish(
        "L2",
        task,
        base,
        {"answer.txt": answer},
        hidden,
        "wrong_output",
        "python3 -B check_format.py",
    )


def a1():
    """Aggregate 5xx counts per endpoint over many log files, filtered by month."""
    rng = random.Random(35)
    endpoints = [
        "/api/orders",
        "/api/users",
        "/api/cart",
        "/api/search",
        "/api/pay",
        "/api/stock",
        "/api/auth",
        "/api/reviews",
        "/api/ship",
        "/api/promo",
    ]
    weights = dict(zip(endpoints, (9, 3, 6, 4, 12, 2, 5, 1, 7, 3)))
    counts = {e: 0 for e in endpoints}
    base = {}
    for f in range(1, 17):
        lines = []
        for _ in range(rng.randint(150, 260)):
            month = rng.choice((11, 12, 12, 12))
            e = rng.choice(endpoints)
            bad = rng.random() < weights[e] / 60
            code = (
                rng.choice((500, 502, 503, 504))
                if bad
                else rng.choice((200, 200, 201, 204, 301, 400, 404, 429))
            )
            if month == 11 and e == "/api/search" and rng.random() < 0.6:
                code = 503  # November outage: must be filtered out
            day = f"2026-{month:02d}-{rng.randint(1, 30):02d}T{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:00Z"
            lines.append(f"{day} {rng.choice(('GET', 'POST'))} {e} {code} {rng.randint(3, 900)}ms")
            if month == 12 and code >= 500:
                counts[e] += 1
        base[f"logs/app-{f:02d}.txt"] = "\n".join(sorted(lines)) + "\n"
    top = sorted(counts.items(), key=lambda kv: -kv[1])
    assert top[2][1] > top[3][1] and top[0][1] > top[1][1] > top[2][1], top
    answer = "".join(f"{e} {n}\n" for e, n in top[:3])
    base["summary.txt"] = "TODO\n"
    base["check_format.py"] = (
        "import re\n\nrows = open('summary.txt').read().splitlines()\n"
        "assert len(rows) == 3 and all(re.fullmatch(r'/\\S+ \\d+', r) for r in rows), rows\n"
        "print('ok')\n"
    )
    hidden = {
        "oracle.py": (
            "print('correct' if open('summary.txt').read().strip().splitlines() == "
            + repr(answer.strip().splitlines())
            + " else 'incorrect')\n"
        )
    }
    task = (
        "Write to summary.txt the three endpoints with the most 5xx responses in December 2026 across "
        "all files in logs/, one per line as 'endpoint count', highest first. Only edit summary.txt. "
        "Check the format with python3 -B check_format.py."
    )
    return finish(
        "A1",
        task,
        base,
        {"summary.txt": answer},
        hidden,
        "wrong_output",
        "python3 -B check_format.py",
    )


def a2():
    """Scan many CSVs to find the categories a lookup table is missing."""
    rng = random.Random(36)
    known = {"cables": 40, "chargers": 25, "cases": 30, "screens": 8, "batteries": 15, "tools": 12}
    rare = ["adapters", "styluses", "mounts", "speakers"]
    base = {}
    for w in range(1, 13):
        rows = ["sku,category,qty"]
        for i in range(rng.randint(30, 60)):
            rows.append(f"W{w:02d}-{i:03d},{rng.choice(sorted(known))},{rng.randint(0, 80)}")
        if w in (3, 7, 7, 11):
            pass
        base[f"data/warehouse-{w:02d}.csv"] = rows
    for cat, w in zip(rare, (3, 7, 7, 11)):
        base[f"data/warehouse-{w:02d}.csv"].insert(
            rng.randint(5, 25), f"W{w:02d}-R{len(cat)},{cat},{rng.randint(0, 20)}"
        )
    base = {k: "\n".join(v) + "\n" for k, v in base.items()}
    table = "".join(f"    {k!r}: {v},\n" for k, v in known.items())
    code = (
        "import csv\nfrom pathlib import Path\n\nTHRESHOLDS = {\n" + table + "}\n\n\n"
        "def needs_reorder():\n    out = []\n    for path in sorted(Path('data').glob('*.csv')):\n"
        "        for row in csv.DictReader(path.open()):\n"
        "            if int(row['qty']) < THRESHOLDS[row['category']]:\n                out.append(row['sku'])\n"
        "    return out\n"
    )
    base["reorder.py"] = code
    fixed = code.replace(table, table + "".join(f"    {k!r}: 10,\n" for k in rare))
    base["run_reorder.py"] = "from reorder import needs_reorder\n\nprint(len(needs_reorder()))\n"
    hidden = {
        "oracle.py": (
            "from reorder import THRESHOLDS, needs_reorder\n\n"
            "print(sorted(THRESHOLDS.items()))\nprint(needs_reorder())\n"
        )
    }
    task = (
        "python3 -B run_reorder.py fails with KeyError because THRESHOLDS in reorder.py lacks some "
        "categories that appear in data/*.csv. Add every missing category with threshold 10 and keep "
        "existing thresholds. Only edit reorder.py."
    )
    return finish(
        "A2", task, base, {"reorder.py": fixed}, hidden, "KeyError", "python3 -B run_reorder.py"
    )


if __name__ == "__main__":
    for make in (s1, s2, l1, l2, a1, a2):
        key = make()
        case = json.loads((HERE / f"{key}.json").read_text())
        print(
            key,
            "sealed" if key in SEALED else "dev",
            len(case["base"]),
            "files",
            sum(len(t) for t in case["base"].values()),
            "bytes",
            file=sys.stderr,
        )
