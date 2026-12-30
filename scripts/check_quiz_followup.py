"""Replay the ADR0074 wire examples offline against the frozen ADR0073 submissions."""

import json
import re
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from referencing import Registry
from referencing.jsonschema import DRAFT202012

API = Path(__file__).resolve().parents[1] / "docs/api"


def read(name):
    return json.loads((API / name).read_text())


BASIC = read("basic-quiz.openapi.json")
SPEC = read("quiz-followup.openapi.json")
EXAMPLES = read("quiz-followup.examples.json")
ORIGINAL = read("basic-quiz.after.json")
PAPERS = {
    x["response"]["submission_id"]: x
    for x in ORIGINAL
    if x["method"] == "POST"
    and x["status"] == 200
    and x["path"].endswith("/submissions")
}
BASE = "https://example.test/docs/api/"
REGISTRY = Registry().with_resource(
    BASE + "basic-quiz.openapi.json",
    DRAFT202012.create_resource(read("basic-quiz.openapi.json")),
)


def validate(value, schema):
    full = {
        "$id": BASE + "quiz-followup.openapi.json",
        "components": SPEC["components"],
        **schema,
    }
    Draft202012Validator(
        full, registry=REGISTRY, format_checker=FormatChecker()
    ).validate(value)


def http(case):
    spec = BASIC if re.search(r"/submissions/[^/]+$", case["path"]) else SPEC
    for route, methods in spec["paths"].items():
        match = re.fullmatch(re.sub(r"{(\w+)}", r"(?P<\1>[^/]+)", route), case["path"])
        if match:
            break
    assert match
    op = methods[case["method"].lower()]
    args = match.groupdict()
    query = case.get("query", {})
    assert query.keys() <= {p["name"] for p in op["parameters"] if p["in"] == "query"}
    for p in op["parameters"]:
        source = {"path": args, "header": case.get("headers", {}), "query": query}[
            p["in"]
        ]
        if p.get("required") or p["name"] in source:
            validate(source[p["name"]], p["schema"])
    if "requestBody" in op:
        validate(
            case["body"], op["requestBody"]["content"]["application/json"]["schema"]
        )
        assert case["headers"]["X-CSRF-Token"] == "fixture-" + case["actor"]
        assert case["headers"]["Origin"] == "https://example.test"
    else:
        assert "body" not in case
    response = op["responses"][str(case["status"])]
    schema = response["content"]["application/json"]["schema"]
    if spec is BASIC:
        Draft202012Validator({"components": BASIC["components"], **schema}).validate(
            case["response"]
        )
        return "replayOriginal", args
    validate(case["response"], schema)
    return op["operationId"], args


def entry(review, item, count, revision=1, marked=False):
    q = item["question"]
    return {
        **{
            k: review[k]
            for k in ("course_id", "course_version", "paper_id", "submission_id")
        },
        **{k: q[k] for k in ("version", "question_id", "kind", "prompt")},
        "origin": "original",
        "topics": [{"id": t["id"], "name": t["name"]} for t in item["topics"]],
        "difficulty": item["dimensions"]["difficulty"],
        "incorrect_count": count,
        "revision": revision,
        "consolidated": marked,
    }


def independent(fact, result, known):
    return (
        fact["source"] == "variant"
        and result in {"correct", "incorrect"}
        and fact["novelty_check"] == "distinct"
        and fact["hint_seen"] is False
        and bool(fact["target"] and fact["topic_id"] and fact["reviewed_family"])
        and fact["reviewed_family"] not in known
    )


def check_evidence(case, source, feedback, families):
    fact = case["evidence"]
    assert fact["source"] == source
    assert all(fact[k] == feedback["question"][k] for k in ("question_id", "version"))
    assert fact["topic_id"] in {t["id"] for t in feedback["topics"]}
    scope = (case["actor"], case["body"]["course_id"], fact["topic_id"], fact["target"])
    known = families.setdefault(scope, set())
    assert fact["first_independent"] is independent(fact, feedback["result"], known)
    known.add(fact["reviewed_family"])


def replay(cases):
    book, receipts, jobs = {}, {}, {}
    attempts = {}
    timestamps = {}
    # Reviewed equivalence group for the stack fixture's original question.
    families = {("studentA", "stack", "t0", "栈的访问顺序"): {"stack-last-push"}}
    seen = set()
    for sid, paper in PAPERS.items():
        for f in paper["response"]["items"]:
            if f["result"] == "incorrect":
                k = sid, f["question"]["question_id"], "original"
                book[k] = entry(paper["response"], f, 1)
                attempts[k] = [("after_class", f)]
    for case in cases:
        op, params = http(case)
        if op == "replayOriginal":
            assert case == next(
                x for x in ORIGINAL if x["path"] == case["path"] and x["status"] == 200
            )
            seen.add(case["response"]["submission_id"])
            continue
        seen.add(op)
        actor, result, body = case["actor"], case["response"], case.get("body")
        if op == "listMistakes":
            query = case.get("query", {})
            if actor == "guest":
                assert result == {"code": "LOGIN_REQUIRED"}
                continue
            if (
                "topic_id" in query
                and not {"course_id", "course_version"} <= query.keys()
            ):
                assert result == {"code": "INVALID_INPUT"}
                continue
            assert case["status"] == 200
            expected = [
                e
                for (s, _, _), e in book.items()
                if PAPERS[s]["actor"] == actor
                and not case.get("revoked")
                and all(
                    (
                        v in [t["id"] for t in e["topics"]]
                        if k == "topic_id"
                        else e[k] == v
                    )
                    for k, v in query.items()
                )
            ]
            assert [e for g in result["groups"] for e in g["entries"]] == expected
            assert all(
                e["course_id"] == g["course_id"]
                for g in result["groups"]
                for e in g["entries"]
            )
            continue
        sid, qid = params["submission_id"], params["question_id"]
        key = sid, qid, params.get("origin", "original")
        paper = PAPERS[sid]
        review = paper["response"]
        f = next(i for i in review["items"] if i["question"]["question_id"] == qid)
        q = f["question"]
        assert params.get("course_id", review["course_id"]) == review["course_id"]
        if case.get("shared") and actor == "guest":
            assert result == {"code": "LOGIN_REQUIRED"}
            continue
        if actor != paper["actor"] or case.get("revoked"):
            assert result == {"code": "NOT_FOUND"}
            continue
        if body:
            if (
                case.get("changed")
                or body["version"] != q["version"]
                or any(
                    body[k] != review[k]
                    for k in ("course_id", "course_version", "paper_id")
                )
            ):
                assert result == {"code": "STALE_VERSION"}
                continue
            receipt = actor, case["path"], case["headers"]["Idempotency-Key"]
            if receipt in receipts:
                old, response = receipts[receipt]
                assert result == (response if old == body else {"code": "KEY_REUSED"})
                continue
            if case["status"] < 300:
                receipts[receipt] = body, result
        if op.endswith(("Variant", "Explanation")):
            variant = op.endswith("Variant")
            job = key, variant
            prev = jobs.get(job, {"state": "idle", "generation": 0})
            state, generation = prev["state"], prev["generation"]
            if f["result"] == "blank" or (variant and f["result"] != "incorrect"):
                assert result == {"code": "NOT_ELIGIBLE"}
                continue
            if case.get("disabled"):
                assert result == {"code": "GENERATION_DISABLED"}
                continue
            if op.startswith("start"):
                if state == "unknown":
                    assert result == {"code": "UNKNOWN_DISPATCH"}
                    continue
                if body["generation"] != generation:
                    assert result == {"code": "STALE_GENERATION"}
                    continue
                if state == "submitted":
                    assert result == {"code": "ALREADY_SUBMITTED"}
                    continue
                assert state == "idle" or (state == "failed" and prev["retryable"])
                assert result == {"state": "running", "generation": generation + 1}
            elif op == "answerVariant":
                assert (
                    state == "ready"
                    and body["generation"] == generation == result["generation"]
                )
                feedback = result["feedback"]
                assert feedback["question"] == prev["question"]
                assert all(
                    body["answer"][k] == prev["question"][k]
                    for k in ("question_id", "version")
                )
                assert (
                    feedback["reference"] == ["b"] and feedback["topics"] == f["topics"]
                )
                assert feedback["response"] == body["answer"]["value"] == ["a"]
                assert feedback["result"] == "incorrect"
                check_evidence(case, "variant", feedback, families)
                vk = sid, qid, "variant"
                book[vk] = dict(
                    entry(review, feedback, 1),
                    origin="variant",
                    question_id=qid,
                    version=q["version"],
                )
                attempts[vk] = [("variant", feedback)]
            else:
                assert result["generation"] == generation
                if state == "unknown":
                    assert case.get("reconciled") or prev == result
                elif state != "running":
                    assert prev == result
                if variant and result["state"] == "ready":
                    assert (
                        result["question"]["question_id"] != qid
                        and result["question"]["prompt"] != q["prompt"]
                    )
            jobs[job] = result
        elif op == "bookmarkEssay":
            assert f["result"] == "self"
            assert result == book.setdefault(key, entry(review, f, 0))
            attempts.setdefault(key, [("after_class", f)])
        else:
            e = book[key]
            if body and body["revision"] != e["revision"]:
                assert result == {"code": "REVISION_CONFLICT"}
                continue
            first = attempts[key][0][1]
            actual = first["question"]
            if op == "readRedo":
                assert result == {"revision": e["revision"], "question": actual}
            elif op == "markConsolidated":
                if e["consolidated"] != body["consolidated"]:
                    e.update(
                        revision=e["revision"] + 1, consolidated=body["consolidated"]
                    )
                assert result == e
            else:
                if op == "answerRedo":
                    answer = body["answer"]
                    assert all(
                        answer[k] == actual[k] for k in ("question_id", "version")
                    )
                    value = answer["value"]
                    if actual["kind"] == "essay":
                        assert isinstance(value, str) and value.strip()
                        grade = "self"
                    else:
                        assert len(value) == 1 and value[0] in {
                            o["id"] for o in actual["options"]
                        }
                        grade = (
                            "correct" if value == first["reference"] else "incorrect"
                        )
                    feedback = dict(first, response=value, result=grade)
                    if grade != "self":
                        check_evidence(case, "redo", feedback, families)
                    attempts[key].append(("redo", feedback))
                    e["revision"] += 1
                    if grade == "incorrect":
                        e["incorrect_count"] += 1
                        e["consolidated"] = False
                times = [datetime.fromisoformat(a["at"]) for a in result["attempts"]]
                prior = timestamps.get(key, [])
                assert times == sorted(times) and times[: len(prior)] == prior
                timestamps[key] = times
                assert result["entry"] == e
                assert [
                    (a["source"], a["feedback"]) for a in result["attempts"]
                ] == attempts[key]
    assert seen == set(PAPERS) | {
        o["operationId"] for methods in SPEC["paths"].values() for o in methods.values()
    }
    for paper in PAPERS.values():
        assert any(
            x["method"] == "GET"
            and x["path"].endswith("/" + paper["response"]["submission_id"])
            and x["response"] == paper["response"]
            for x in ORIGINAL
        )


def main():
    for schema in SPEC["components"]["schemas"].values():
        Draft202012Validator.check_schema(schema)
    replay(EXAMPLES)
    fact = EXAMPLES[14]["evidence"]
    for outcome in ("correct", "incorrect"):
        assert independent(fact, outcome, set())
        assert not independent(fact, outcome, {fact["reviewed_family"]})
        for change in (
            {"novelty_check": "renumbered"},
            {"novelty_check": "reordered"},
            {"source": "redo"},
            {"hint_seen": True},
            {"hint_seen": None},
            {"target": None},
        ):
            assert not independent({**fact, **change}, outcome, set())
    for index in (3, 9):
        invalid = deepcopy(EXAMPLES[index])
        invalid["response"]["state"] = "unknown"
        try:
            http(invalid)
        except ValidationError:
            continue
        raise AssertionError("202 must return running")
    mutations = [
        (0, "response.groups.0.entries.0.incorrect_count", 2),
        (1, "response.attempts.0.feedback.result", "correct"),
        (3, "actor", "studentB"),
        (4, "revoked", True),
        (4, "changed", True),
        (4, "body.generation", 1),
        (7, "body.generation", 0),
        (9, "body.course_version", "v2"),
        (12, "response.code", "NOT_READY"),
        (13, "reconciled", False),
        (13, "response.question.reference", ["b"]),
        (14, "body.answer.version", 2),
        (14, "response.feedback.result", "correct"),
        (17, "response.question.explanation", "leak"),
        (18, "response.attempts.1.source", "after_class"),
        (19, "body.revision", 2),
        (22, "query.consolidated", False),
        (28, "body.score", 1),
        (31, "disabled", True),
        (33, "response.code", "NOT_READY"),
        (37, "response.code", "CSRF_FAILED"),
        (38, "response.entry.origin", "original"),
        (39, "response.question.question_id", "q0_1"),
        (40, "response.entry.incorrect_count", 0),
        (43, "response.items.0.result", "correct"),
        (0, "revoked", True),
        (27, "actor", "guest"),
        (0, "query", {"topic_id": "t0"}),
        (45, "revoked", False),
        (46, "actor", "studentB"),
        (48, "query.course_version", "v1"),
        (50, "response.revision", 4),
        (51, "response.attempts.0.feedback.result", "incorrect"),
        (53, "response.attempts.1.feedback.result", "correct"),
        (53, "response.entry.incorrect_count", 1),
        (54, "response.attempts.1.source", "after_class"),
        (55, "response.revision", 1),
        (18, "response.attempts.0.at", "2036-12-26T01:30:00Z"),
        (14, "evidence.first_independent", False),
        (14, "evidence.hint_seen", True),
        (14, "evidence.reviewed_family", "stack-last-push"),
        (14, "evidence.target", None),
        (18, "evidence.first_independent", True),
        (40, "evidence.first_independent", True),
    ]
    for index, path, bad in mutations:
        cases = deepcopy(EXAMPLES)
        node = cases[index]
        *parts, last = path.split(".")
        for part in parts:
            node = node[int(part) if part.isdigit() else part]
        node[last] = bad
        try:
            replay(cases)
        except (ValidationError, AssertionError):
            continue
        raise AssertionError((index, path))
    print(
        f"{len(PAPERS)} submissions, {len(EXAMPLES)} exchanges, {len(mutations)} mutations rejected"
    )


if __name__ == "__main__":
    main()
