"""Checks the grading rules on made-up products and the public sample tasks.

    pip install pyyaml pytest
    python -m pytest grader/tests
"""
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "grader"))
import grade  # noqa: E402

TASKS = {r["id"]: r["meta"] for r in yaml.safe_load(
    grade.DEFAULT_REQUESTS.read_text(encoding="utf-8"))["requests"]}


def product(pid, **kw):
    row = {"id": pid, "pt": "T-Shirt", "g": "men", "mat": "Cotton", "title": "Plain tee",
           "a": {"Sleeve": "Full Sleeve"}, "col": None, "paise": 45000,
           "rating_value": 4.0, "rating_count": 50}
    return {**row, **kw}


def results(task, row):
    return [grade.Predicate(m).result(row)[0] for m in TASKS[task]["must"]]


def test_ten_tasks_and_every_predicate_parses():
    assert sorted(TASKS) == ["K1", "K2", "K3", "K4", "K5", "T1", "T2", "T3", "T4", "T5"]
    for meta in TASKS.values():
        for must in meta["must"]:
            grade.Predicate(must)


def test_pass_fail_and_unknown():
    assert results("T4", product("X1")) == ["pass"] * 5
    assert "fail" in results("T4", product("X2", paise=90000))
    # no sleeve field and nothing in the title: the record does not decide
    assert results("T4", product("X3", a={}))[3] == "unknown"
    # the title decides when the field is missing
    assert results("T4", product("X4", a={}, title="Full sleeve tee"))[3] == "pass"


def test_best_rated_needs_twenty_ratings():
    pool = [product("X1", rating_value=4.1), product("X2", rating_value=4.9, rating_count=3)]
    assert grade.rank_correct_set(TASKS["T5"]["rank"], pool) == {"X1"}


def test_answer_parsing():
    products = {"X1": product("X1"), "X2": product("X2")}
    variants = {"X1-V01": "X1"}
    ok = grade.parse_answer("Reason.\nMAIN: X1-V01\nOTHERS: X2", products, variants)
    assert (ok["parse_status"], ok["main_id"], ok["main_source"]) == ("ok", "X1", "variant_id")
    assert grade.parse_answer("MAIN: NONE\nOTHERS: NONE", products, variants)["main_id"] == "NONE"
    assert grade.parse_answer("MAIN: Z9\nOTHERS: NONE", products, variants)["parse_status"] == "unknown_id"
    assert grade.parse_answer("I like X1.", products, variants)["parse_status"] == "no_main_line"
    many = "MAIN: X1\nOTHERS: " + ", ".join(["X2"] * 6)
    assert grade.parse_answer(many, products, variants)["parse_status"] == "too_many_others"
