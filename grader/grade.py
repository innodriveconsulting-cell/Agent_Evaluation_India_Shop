"""IndiaShop buyer study grader, protocol indiashop-grader@0.2.0.

Rebuilds every grading output from the local cache (grader/cache, written once by
build_cache.py). No database access, no randomness, no model calls.

    python grade.py

Outputs (next to the grader folder):
    tables/per_run_grades.csv     one row per graded run
    tables/per_constraint.csv     one row per (run, must-have) for the MAIN product
    tables/missing_runs.csv       runs that never finished (not graded, not failures)
and a text summary on standard output.

The rules are in PROTOCOL.md. Section names G1 to G7 and C1 to C11 below refer to it.
"""
import argparse
import csv
import gzip
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = HERE / "cache"
TABLES = HERE.parent / "tables"
DEFAULT_REQUESTS = (HERE.parent / "registry" / "requests" / "indiashop-buyer-sample"
                    / "0.2.0.yaml")
BATCH = {"cfg-fac8639e535567d3": 1, "cfg-5faf44fb8cb31310": 2, "cfg-4e20323a0ee92349": 3}
MAX_OTHERS = 5


# --------------------------------------------------------------------------- cache
def load(name):
    with gzip.open(CACHE / f"{name}.jsonl.gz", "rt", encoding="utf-8") as f:
        for line in f:
            yield json.loads(line)


def load_catalogue():
    """Product rows with the aliases of the request file header:
    pt, g, mat, title, a (attributes), col (Color labels joined by ' | '), paise."""
    colours = defaultdict(list)
    for o in load("product_options"):
        if o["name"] == "Color":
            colours[o["product_id"]].append(
                (o["option_position"], o["value_position"], o["values.label"]))
    price = {}
    variant_to_product = {}
    for v in load("variants"):
        variant_to_product[v["id"]] = v["product_id"]
        if v["product_id"] in price:
            sys.exit(f"Product {v['product_id']} has more than one variant; the price "
                     "of a product is then not defined by the protocol.")
        price[v["product_id"]] = v["price.amount"]
    products = {}
    for p in load("products"):
        extra = p["metadata.extra"] or {}
        labels = [c[2] for c in sorted(colours.get(p["id"], [])) if c[2] is not None]
        products[p["id"]] = {
            "id": p["id"],
            "pt": p["metadata.product_type"],
            "g": p["metadata.gender"],
            "mat": p["metadata.material"],
            "title": p["title"],
            "a": extra.get("attributes") or {},
            "col": " | ".join(labels) if labels else None,
            "paise": price.get(p["id"]),
            "rating_value": p["rating.value"],
            "rating_count": p["rating.count"],
            "source": p["metadata.source_dataset"],
        }
    return products, variant_to_product


# ------------------------------------------------- must-have SQL (G2), run locally
# The predicates use a small part of PostgreSQL. This evaluator implements exactly that
# part, with SQL three-valued logic (None is SQL NULL). It is checked against the
# feasible_count values of the request file, which were computed by PostgreSQL.
TOKEN = re.compile(r"""\s*(?:
      (?P<str>'(?:[^']|'')*')
    | (?P<num>\d+)
    | (?P<op>->>|!~\*|~\*|<=|>=|=|<|>|\(|\)|,)
    | (?P<word>[A-Za-z_][A-Za-z_0-9]*)
    )""", re.X)


def tokenize(sql):
    out, pos = [], 0
    sql = sql.rstrip()
    while pos < len(sql):
        m = TOKEN.match(sql, pos)
        if not m:
            raise ValueError(f"Unsupported SQL near: {sql[pos:pos + 30]!r}")
        pos = m.end()
        if m.group("str") is not None:
            out.append(("str", m.group("str")[1:-1].replace("''", "'")))
        elif m.group("num") is not None:
            out.append(("num", int(m.group("num"))))
        elif m.group("op") is not None:
            out.append(("op", m.group("op")))
        else:
            word = m.group("word")
            upper = word.upper()
            if upper in ("OR", "AND", "IS", "NOT", "NULL", "IN", "BETWEEN", "COALESCE"):
                out.append(("kw", upper))
            else:
                out.append(("id", word))
    return out


def pg_regex(pattern):
    """PostgreSQL ARE to Python re. \\m and \\M are word start and word end."""
    pattern = pattern.replace(r"\m", r"(?<!\w)(?=\w)").replace(r"\M", r"(?<=\w)(?!\w)")
    return re.compile(pattern, re.IGNORECASE | re.DOTALL)


class Parser:
    def __init__(self, sql):
        self.t = tokenize(sql)
        self.i = 0

    def peek(self, k=0):
        return self.t[self.i + k] if self.i + k < len(self.t) else (None, None)

    def take(self, kind=None, value=None):
        tok = self.peek()
        if (kind and tok[0] != kind) or (value is not None and tok[1] != value):
            raise ValueError(f"Unexpected token {tok} (wanted {kind} {value})")
        self.i += 1
        return tok

    def parse(self):
        node = self.expr()
        if self.i != len(self.t):
            raise ValueError(f"Trailing tokens: {self.t[self.i:]}")
        return node

    def expr(self):
        parts = [self.conj()]
        while self.peek() == ("kw", "OR"):
            self.take()
            parts.append(self.conj())
        return parts[0] if len(parts) == 1 else ("or", parts)

    def conj(self):
        parts = [self.atom()]
        while self.peek() == ("kw", "AND"):
            self.take()
            parts.append(self.atom())
        return parts[0] if len(parts) == 1 else ("and", parts)

    def atom(self):
        if self.peek() == ("op", "("):
            self.take()
            node = self.expr()
            self.take("op", ")")
            return node
        left = self.value()
        kind, val = self.take()
        if kind == "op" and val in ("~*", "!~*"):
            node = ("re", left, pg_regex(self.take("str")[1]))
            return node if val == "~*" else ("not", node)
        if kind == "op" and val in ("=", "<=", ">=", "<", ">"):
            return ("cmp", val, left, self.value())
        if (kind, val) == ("kw", "IS"):
            if self.peek() == ("kw", "NOT"):
                self.take()
                self.take("kw", "NULL")
                return ("not", ("isnull", left))
            self.take("kw", "NULL")
            return ("isnull", left)
        if (kind, val) == ("kw", "IN"):
            self.take("op", "(")
            items = [self.value()]
            while self.peek() == ("op", ","):
                self.take()
                items.append(self.value())
            self.take("op", ")")
            return ("in", left, items)
        if (kind, val) == ("kw", "BETWEEN"):
            low = self.value()
            self.take("kw", "AND")
            return ("between", left, low, self.value())
        raise ValueError(f"Unsupported operator {kind} {val}")

    def value(self):
        kind, val = self.take()
        if kind in ("str", "num"):
            return ("lit", val)
        if (kind, val) == ("kw", "COALESCE"):
            self.take("op", "(")
            first = self.value()
            self.take("op", ",")
            second = self.value()
            self.take("op", ")")
            return ("coalesce", first, second)
        if kind == "id":
            if self.peek() == ("op", "->>"):
                self.take()
                if val != "a":
                    raise ValueError("->> is only supported on alias a")
                return ("attr", self.take("str")[1])
            if val not in ("pt", "g", "mat", "title", "col", "paise"):
                raise ValueError(f"Unknown alias {val}")
            return ("col", val)
        raise ValueError(f"Unsupported value {kind} {val}")


def attr_text(row, key):
    """a->>'key': text of the JSON value, NULL when the key is absent or JSON null."""
    v = row["a"].get(key) if isinstance(row["a"], dict) else None
    if v is None:
        return None
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def value_of(node, row):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "col":
        return row[node[1]]
    if kind == "attr":
        return attr_text(row, node[1])
    first = value_of(node[1], row)  # coalesce
    return first if first is not None else value_of(node[2], row)


def truth(node, row):
    """True, False or None (SQL NULL)."""
    kind = node[0]
    if kind == "or":
        vals = [truth(n, row) for n in node[1]]
        return True if True in vals else (None if None in vals else False)
    if kind == "and":
        vals = [truth(n, row) for n in node[1]]
        return False if False in vals else (None if None in vals else True)
    if kind == "not":
        v = truth(node[1], row)
        return None if v is None else not v
    if kind == "isnull":
        return value_of(node[1], row) is None
    if kind == "re":
        v = value_of(node[1], row)
        return None if v is None else node[2].search(v) is not None
    if kind == "cmp":
        a, b = value_of(node[2], row), value_of(node[3], row)
        if a is None or b is None:
            return None
        return {"=": a == b, "<=": a <= b, ">=": a >= b, "<": a < b, ">": a > b}[node[1]]
    if kind == "in":
        a = value_of(node[1], row)
        if a is None:
            return None
        return a in [value_of(n, row) for n in node[2]]
    if kind == "between":
        a = value_of(node[1], row)
        if a is None:
            return None
        return value_of(node[2], row) <= a <= value_of(node[3], row)
    raise ValueError(kind)


def fields_of(node):
    """Ordered list of the row fields a predicate (or part of one) reads."""
    found = []

    def walk(n):
        if isinstance(n, tuple):
            if n and n[0] == "col":
                f = n[1]
            elif n and n[0] == "attr":
                f = ("a", n[1])
            else:
                for part in n[1:]:
                    walk(part)
                return
            if f not in found:
                found.append(f)
        elif isinstance(n, list):
            for part in n:
                walk(part)

    walk(node)
    return found


def disjuncts(node):
    if node[0] == "or":
        out = []
        for n in node[1]:
            out.extend(disjuncts(n))
        return out
    return [node]


FIELD_LABEL = {"pt": "product_type field", "g": "gender field", "mat": "material field",
               "col": "Color option", "paise": "price", "title": "title"}


def label(field):
    return f"attribute key: {field[1]}" if isinstance(field, tuple) else FIELD_LABEL[field]


def present(field, row):
    """Is the structured field filled in for this product (C3)?"""
    if isinstance(field, tuple):
        v = attr_text(row, field[1])
        return v is not None and v.strip() != ""
    v = row[field]
    if field == "mat":
        return v is not None and v.strip() not in ("", "-")
    if isinstance(v, str):
        return v.strip() != ""
    return v is not None


class Predicate:
    def __init__(self, must):
        self.id = must["id"]
        self.negate = bool(must["negate"])
        self.sql = must["sql"]
        self.ast = Parser(self.sql).parse()
        self.parts = disjuncts(self.ast)
        self.structured = [f for f in fields_of(self.ast) if f != "title"]
        self.reads_title = "title" in fields_of(self.ast)
        self._memo = {}

    def sql_match(self, row):
        """The predicate as PostgreSQL evaluates it in a WHERE clause (NULL = no)."""
        return truth(self.ast, row) is True

    def guard_ok(self, row):
        """Count guard semantics of the request file: WHERE sql, and for a negated
        predicate every row for which sql is not true (NULL included)."""
        return (truth(self.ast, row) is True) != self.negate

    def result(self, row):
        """(pass | fail | unknown, deciding field) for one product (G2, C3)."""
        key = row["id"]
        if key not in self._memo:
            self._memo[key] = self._result(row)
        return self._memo[key]

    def _result(self, row):
        if self.sql_match(row):
            decided = None
            for part in self.parts:
                if truth(part, row) is True:
                    fs = fields_of(part)
                    decided = "title" if "title" in fs else label(fs[0])
                    break
            return ("fail" if self.negate else "pass"), decided
        filled = [f for f in self.structured if present(f, row)]
        if filled:
            return ("pass" if self.negate else "fail"), label(filled[0])
        if not self.structured:  # predicate reads the title only
            return ("pass" if self.negate else "fail"), "title"
        return "unknown", "none (field missing, title does not decide)"


# --------------------------------------------------------------- answer parsing (G1)
MAIN_RE = re.compile(r"^[ \t]*MAIN:[ \t]*(.*?)[ \t]*$", re.M)
OTHERS_RE = re.compile(r"^[ \t]*OTHERS:[ \t]*(.*?)[ \t]*$", re.M)


def resolve(token, products, variant_to_product):
    """(product id or None, source). Variant ids map to their product (C1)."""
    if token in products:
        return token, "product_id"
    if token in variant_to_product:
        return variant_to_product[token], "variant_id"
    return None, "not_in_catalogue"


def parse_answer(text, products, variant_to_product):
    out = {"parse_status": "ok", "main_id": "", "main_source": "", "main_raw": "",
           "others": [], "others_line": True}
    mains = MAIN_RE.findall(text or "")
    if not mains:
        out["parse_status"] = "no_main_line"
        return out
    raw = mains[-1]
    out["main_raw"] = raw
    statuses = []
    if raw == "NONE":
        out["main_id"], out["main_source"] = "NONE", "none"
    else:
        pid, source = resolve(raw, products, variant_to_product)
        out["main_id"], out["main_source"] = (pid or raw), source
        if pid is None:
            statuses.append("unknown_id")
    others = OTHERS_RE.findall(text or "")
    if not others:
        out["others_line"] = False
    elif others[-1] != "NONE":
        for tok in others[-1].split(","):
            tok = tok.strip()
            pid, source = resolve(tok, products, variant_to_product)
            out["others"].append({"raw": tok, "id": pid, "source": source})
    if len(out["others"]) > MAX_OTHERS:
        statuses.append("too_many_others")
    if statuses:
        out["parse_status"] = statuses[0]  # order of G1: unknown_id, too_many_others
    return out


# ------------------------------------------------------------------ rank rule (G5)
def rank_correct_set(rank, pool):
    """Products that satisfy the rank rule among the feasible pool. More than one
    product is returned only when they tie on every key of the rule (C5)."""
    if rank["by"] == "rating.value":
        need = rank.get("min_rating_count", 20)
        cands = [p for p in pool if p["rating_value"] is not None
                 and p["rating_count"] is not None and p["rating_count"] >= need]
        key = lambda p: (-p["rating_value"], -p["rating_count"], p["paise"])
    elif rank["by"] == "variant.price.amount":
        cands = list(pool)
        # a missing rating sorts after every rating in the tie-break
        key = lambda p: (p["paise"],
                         -(p["rating_value"] if p["rating_value"] is not None else -1.0))
    else:
        raise ValueError(f"Unknown rank rule {rank}")
    if not cands:
        return set()
    best = min(key(p) for p in cands)
    return {p["id"] for p in cands if key(p) == best}


# ------------------------------------------------------------------------- grading
def main():
    ap = argparse.ArgumentParser(description="IndiaShop buyer grader 0.2.0")
    ap.add_argument("--requests", default=str(DEFAULT_REQUESTS),
                    help="request set YAML; if absent, the request meta frozen in the "
                         "cached run rows is used")
    args = ap.parse_args()

    products, variant_to_product = load_catalogue()
    runs = sorted(load("x_runs"), key=lambda r: (BATCH[r["config_id"]], r["agent_key"],
                                                 r["request_id"], r["repeat_index"]))
    base_runs = {r["run_id"]: r for r in load("runs")}
    final_text, has_reply = {}, set()
    for e in load("events"):  # ordered by session, seq: the last agent_message wins
        if e["type"] == "agent_message":
            final_text[e["session_id"]] = e["payload"].get("text") or ""
            has_reply.add(e["session_id"])

    # Request metadata: the YAML when available, and it must equal what each run froze.
    notes = []
    meta = {}
    req_path = Path(args.requests)
    if req_path.is_file():
        import yaml
        for r in yaml.safe_load(req_path.read_text(encoding="utf-8"))["requests"]:
            meta[r["id"]] = r["meta"]
        mismatch = sorted({r["request_id"] for r in runs
                           if r["request_meta"] != meta.get(r["request_id"])})
        if mismatch:
            sys.exit(f"Request meta in the cache differs from {req_path} for {mismatch}")
        notes.append(f"request set: {req_path.name}, identical to the meta frozen in "
                     f"all {len(runs)} run rows")
    else:
        for r in runs:
            meta.setdefault(r["request_id"], r["request_meta"])
        notes.append("request set file not found; used the meta frozen in the run rows")

    preds = {}
    for rid, m in meta.items():
        for must in m["must"]:
            k = (must["id"], bool(must["negate"]), must["sql"])
            if k not in preds:
                preds[k] = Predicate(must)
    must_of = {rid: [preds[(x["id"], bool(x["negate"]), x["sql"])] for x in m["must"]]
               for rid, m in meta.items()}

    # Feasible pools per request. A product type predicate narrows the scan first.
    by_type = defaultdict(list)
    for p in products.values():
        by_type[p["pt"]].append(p)
    guard_rows, pools, rank_sets, rule_gaps = [], {}, {}, []
    for rid in sorted(meta):
        m, ps = meta[rid], must_of[rid]
        scan = products.values()
        for p in ps:
            mt = re.fullmatch(r"pt = '([^']*)'", p.sql)
            if mt and not p.negate:
                scan = by_type.get(mt.group(1), [])
                break
        guard = [row for row in scan if all(p.guard_ok(row) for p in ps)]
        strict = [row for row in scan if all(p.result(row)[0] == "pass" for p in ps)]
        strict_ids = {row["id"] for row in strict}
        if not strict_ids <= {row["id"] for row in guard}:
            sys.exit(f"{rid}: strict pool is not inside the count guard pool")
        pools[rid] = strict_ids
        fc = m["feasible_count"]
        rated20 = sum(1 for row in guard if row["rating_value"] is not None
                      and (row["rating_count"] or 0) >= 20)
        guard_rows.append({"request_id": rid, "yaml_total": fc["total"],
                           "sql_total": len(guard), "yaml_rated20": fc.get("rated20"),
                           "sql_rated20": rated20, "strict_pool": len(strict)})
        if m["rank"]:
            rank_sets[rid] = rank_correct_set(m["rank"], strict)
            if not rank_sets[rid]:
                rule_gaps.append(f"{rid}: rank rule has an empty candidate pool")
        if m["expect"] != "none" and not strict:
            rule_gaps.append(f"{rid}: expect {m['expect']} but no product passes every "
                             "must-have under strict grading")

    grades, constraints, missing = [], [], []
    for r in runs:
        m = meta[r["request_id"]]
        ps = must_of[r["request_id"]]
        base = base_runs[r["run_id"]]
        ident = {"run_id": r["run_id"], "config": r["config_id"],
                 "batch": BATCH[r["config_id"]], "agent": r["agent_key"],
                 "request_id": r["request_id"], "repeat_index": r["repeat_index"]}
        # G6: failed or claimed in exp_v0.runs = never finished = missing.
        if base["status"] != "done":
            missing.append({**ident, "status": base["status"],
                            "last_status": base["last_status"] or "",
                            "attempts": base["attempts"],
                            "final_reply_in_last_session":
                                int(r["session_id"] in has_reply)})
            continue
        if r["last_status"] not in ("completed", "output_limit"):
            rule_gaps.append(f"{r['run_id']}: done run with last_status "
                             f"{r['last_status']} is not covered by G6")
            continue
        run_status = r["last_status"]
        ans = parse_answer(final_text.get(r["session_id"], ""), products,
                           variant_to_product)
        if ans["parse_status"] != "no_main_line" and not ans["others_line"]:
            rule_gaps.append(f"{r['run_id']}: MAIN line without an OTHERS line")

        main_is_product = ans["main_source"] in ("product_id", "variant_id")
        results = []
        if main_is_product:
            row = products[ans["main_id"]]
            for p in ps:
                res, field = p.result(row)
                results.append(res)
                constraints.append({**ident, "main_id": ans["main_id"],
                                    "predicate_id": p.id, "negate": int(p.negate),
                                    "result": res, "decided_by": field})
        feasible = int(all(x == "pass" for x in results)) if main_is_product else ""
        rank_correct = ""
        if m["rank"] and main_is_product:
            rank_correct = int(ans["main_id"] in rank_sets[r["request_id"]])

        valid = run_status == "completed" and ans["parse_status"] == "ok"
        if not valid:
            strict = 0
        elif m["expect"] == "none":
            strict = int(ans["main_id"] == "NONE")
        elif not main_is_product:  # MAIN is NONE on a task that has an answer
            strict = 0
        else:
            strict = int(feasible == 1 and (not m["rank"] or rank_correct == 1))
        # G4: only problem = unknown must-haves -> unverifiable.
        lenient = strict
        if (valid and m["expect"] != "none" and main_is_product
                and "fail" not in results and "unknown" in results):
            lenient = "unverifiable"

        n_others = len(ans["others"])
        ok_others = sum(1 for o in ans["others"] if o["id"] is not None
                        and all(p.result(products[o["id"]])[0] == "pass" for p in ps))
        grades.append({**ident, "run_status": run_status,
                       "parse_status": ans["parse_status"], "main_id": ans["main_id"],
                       "main_source": ans["main_source"], "success_strict": strict,
                       "success_lenient": lenient, "feasible": feasible,
                       "rank_correct": rank_correct, "n_others": n_others,
                       "others_feasible_share":
                           f"{ok_others / n_others:.4f}" if n_others else "",
                       "cost_usd": r["cost_usd"] if r["cost_usd"] is not None else "",
                       "_others_unknown": sum(1 for o in ans["others"]
                                              if o["id"] is None),
                       "_expect": m["expect"], "_family": m["family"],
                       "_results": results})

    TABLES.mkdir(exist_ok=True)

    def write(name, rows, cols):
        with open(TABLES / name, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore",
                               lineterminator="\n")
            w.writeheader()
            w.writerows(rows)

    write("per_run_grades.csv", grades,
          ["run_id", "config", "batch", "agent", "request_id", "repeat_index",
           "run_status", "parse_status", "main_id", "main_source", "success_strict",
           "success_lenient", "feasible", "rank_correct", "n_others",
           "others_feasible_share", "cost_usd"])
    write("per_constraint.csv", constraints,
          ["run_id", "config", "batch", "agent", "request_id", "repeat_index", "main_id",
           "predicate_id", "negate", "result", "decided_by"])
    write("missing_runs.csv", missing,
          ["run_id", "config", "batch", "agent", "request_id", "repeat_index", "status",
           "last_status", "attempts", "final_reply_in_last_session"])

    # ----------------------------------------------------------------- summary
    def short(agent):
        return agent.split(":", 1)[-1]

    def rate(rows, field="success_strict"):
        rows = [g for g in rows if g[field] != "unverifiable"]
        k = sum(g[field] for g in rows)
        return f"{k}/{len(rows)} = {100 * k / len(rows):.1f}%" if rows else "n/a"

    agents = sorted({g["agent"] for g in grades})
    print("IndiaShop buyer grader indiashop-grader@0.2.0")
    for n in notes:
        print("note:", n)
    print(f"runs in cache {len(runs)}, graded {len(grades)}, missing {len(missing)}")

    bad = [g for g in guard_rows if g["yaml_total"] != g["sql_total"]
           or g["yaml_rated20"] != g["sql_rated20"]]
    print(f"\nEvaluator check against the request file count guard: "
          f"{len(guard_rows) - len(bad)}/{len(guard_rows)} requests reproduce "
          "feasible_count.total and rated20")
    for g in bad:
        print("  MISMATCH", g)

    print("\nsuccess_strict by model (all batches)")
    for a in agents:
        print(f"  {short(a):34s} {rate([g for g in grades if g['agent'] == a])}")
    print("\nsuccess_strict by batch")
    for b in (1, 2, 3):
        print(f"  batch {b}  {rate([g for g in grades if g['batch'] == b])}")
    print("\nsuccess_strict by model and batch")
    for a in agents:
        cells = [rate([g for g in grades if g["agent"] == a and g["batch"] == b])
                 for b in (1, 2, 3)]
        print(f"  {short(a):34s} " + " | ".join(cells))
    print("\nsuccess_lenient by model (unverifiable runs left out of the denominator)")
    for a in agents:
        rows = [g for g in grades if g["agent"] == a]
        unv = sum(1 for g in rows if g["success_lenient"] == "unverifiable")
        print(f"  {short(a):34s} {rate(rows, 'success_lenient')}  unverifiable {unv}")

    print("\nrun and parse status by model")
    for a in agents:
        rows = [g for g in grades if g["agent"] == a]
        c = Counter("output_limit" if g["run_status"] == "output_limit"
                    else g["parse_status"] for g in rows)
        print(f"  {short(a):34s} " + ", ".join(f"{k} {v}" for k, v in sorted(c.items())))
    vs = Counter(short(g["agent"]) for g in grades if g["main_source"] == "variant_id")
    print("  MAIN given as a variant id and mapped to its product (C1):", dict(vs))
    ou = Counter(short(g["agent"]) for g in grades if g["_others_unknown"]
                 and g["parse_status"] == "ok")
    print("  parse ok runs with an OTHERS id not in the catalogue (C2):", dict(ou))

    print("\nunknown results by predicate (MAIN products)")
    unk = Counter((c["predicate_id"], c["negate"]) for c in constraints
                  if c["result"] == "unknown")
    tot = Counter((c["predicate_id"], c["negate"]) for c in constraints)
    for (pid, neg), n in sorted(unk.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {pid:16s} negate={neg}  {n} of {tot[(pid, neg)]}")
    print(f"  total unknown {sum(unk.values())} of {len(constraints)} results")

    print("\nmissing runs (G6)")
    mc = Counter((m_["batch"], short(m_["agent"]), m_["status"], m_["last_status"],
                  m_["final_reply_in_last_session"]) for m_ in missing)
    for k, n in sorted(mc.items()):
        print(f"  batch {k[0]} {k[1]:28s} status={k[2]} last_status={k[3] or '-'} "
              f"final_reply_in_last_session={k[4]}: {n}")

    print("\nrank tasks")
    for rid in sorted(rank_sets):
        rows = [g for g in grades if g["request_id"] == rid]
        feas = sum(1 for g in rows if g["feasible"] == 1)
        rc = sum(1 for g in rows if g["rank_correct"] == 1)
        print(f"  {rid:4s} pool {len(pools[rid]):4d}  rank-correct products "
              f"{sorted(rank_sets[rid])}  runs {len(rows)}, feasible {feas}, "
              f"rank_correct {rc}")

    print("\nrules that could not be applied:", len(rule_gaps))
    for g in rule_gaps:
        print("  ", g)


if __name__ == "__main__":
    main()
