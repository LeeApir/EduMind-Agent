"""Validate shared HTTP examples and cross-request invariants without starting services."""

import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1] / "docs/api"


def read(part):
    return json.loads((ROOT / f"basic-quiz.{part}.json").read_text())


SPEC = read("openapi")
SCHEMAS = SPEC["components"]["schemas"]
OWNERS = {"stack": "studentA", "banker": "studentB"}


def check(value, schema):
    Draft202012Validator({"components": SPEC["components"], **schema}).validate(value)


def http(case):
    for path, operations in SPEC["paths"].items():
        match = re.fullmatch(re.sub(r"{(\w+)}", r"(?P<\1>[^/]+)", path), case["path"])
        if match:
            break
    else:
        raise ValueError(case["path"])
    op = operations[case["method"].lower()]
    params = match.groupdict()
    for field in op["parameters"]:
        source = params if field["in"] == "path" else case["headers"]
        check(source[field["name"]], field["schema"])
    if "requestBody" in op:
        check(case["body"], op["requestBody"]["content"]["application/json"]["schema"])
        assert case["headers"]["X-CSRF-Token"] == "fixture-" + case["actor"]
    else:
        assert "body" not in case
    response = op["responses"][str(case["status"])]
    check(case["response"], response["content"]["application/json"]["schema"])
    return op["operationId"], params


def answer(q, value):
    if "options" in q:
        choices = {o["id"] for o in q["options"]}
        assert isinstance(value, list) and set(value) <= choices
        assert q["kind"] == "multiple" or len(value) == 1
    else:
        assert isinstance(value, str) and value.strip()


def review(out, questions, draft):
    assert [i["question"] for i in out["items"]] == list(questions.values())
    answers = {a["question_id"]: a["value"] for a in draft["answers"]}
    for item in out["items"]:
        q = item["question"]
        value, reference = item["response"], item["reference"]
        assert value == answers.get(q["question_id"])
        answer(q, reference)
        if value is None:
            expected = "blank"
        elif q["kind"] == "essay":
            expected = "self"
        else:
            correct = (
                set(value) == set(reference)
                if "options" in q
                else value.strip() == reference.strip()
            )
            expected = "correct" if correct else "incorrect"
        assert item["result"] == expected


class Scenario:
    def __init__(self, name):
        self.name = name
        self.revoked = set()
        self.keys = {}
        self.snapshots = {}
        self.papers = {}
        self.drafts = {}
        self.results = {}
        self.receipts = {}
        self.retired = set()

    def allowed(self, course, actor):
        if (course, actor) in self.revoked:
            return False
        if self.name == "shared":
            return actor in {"guest", "studentA", "studentB"}
        if self.name == "designated":
            return actor == "studentB"
        return actor == OWNERS[course]

    def step(self, case, pre):
        op, params = http(case)
        actor, course = case["actor"], params["course_id"]
        body, out = case.get("body"), case["response"]
        status = case["status"]

        def reject(code, expected=409):
            assert (status, out) == (expected, {"code": code})

        if actor == "expired":
            return reject("UNAUTHORIZED", 401)
        if case.get("revoke"):
            self.revoked.add((course, actor))
        if not self.allowed(course, actor):
            return reject("NOT_FOUND", 404)
        if pre:
            assert out.get("state") != "submitted"
        snap = self.snapshots.get(course, {})
        if body:
            assert body["course_id"] == course
            if op == "prepareQuiz" and self.name in {"shared", "designated"}:
                return (
                    reject("LOGIN_REQUIRED", 403)
                    if actor == "guest"
                    else reject("NOT_READY")
                )
            if body["course_version"] != snap.get("course_version"):
                return reject("STALE_VERSION")
            key = (
                actor,
                case["method"],
                case["path"],
                case["headers"]["Idempotency-Key"],
            )
            if key in self.keys:
                original, receipt = self.keys[key]
                if original != body:
                    return reject("KEY_REUSED")
                assert receipt == (status, out)
                return
            if status < 300:
                self.keys[key] = (body, (status, out))
        if op == "prepareQuiz":
            if snap["state"] == "unknown":
                return reject("UNKNOWN_DISPATCH")
            if "generation" not in snap:
                return reject("NOT_READY")
            if body["generation"] != snap["generation"]:
                return reject("STALE_GENERATION")
            if not snap.get("retryable"):
                return reject("NOT_READY")
            assert status == 202 and out["generation"] == body["generation"] + 1
            assert (
                out["course_id"] == course
                and out["course_version"] == body["course_version"]
            )
            self.snapshots[course] = out
            return

        if op == "readQuiz":
            assert status == 200 and out["course_id"] == course
            state = out["state"]
            if case.get("discard"):
                assert state == "preparing" and out["generation"] < snap["generation"]
                assert out["course_version"] == snap["course_version"]
                return
            if snap and snap["course_version"] != out["course_version"]:
                assert out["course_version"] is not None
                assert (course, out["course_version"]) not in self.retired
                assert snap["course_version"] is None or self.name == "replacement"
                self.retired.add((course, snap["course_version"]))
                assert state in {"not_started", "ready", "preparing"}
                snap = {}
            if snap:
                assert snap.get("generation") == out.get("generation")
                if snap["state"] in {"ready", "submitted"}:
                    assert (
                        state in {"ready", "submitted"}
                        and snap["paper_id"] == out["paper_id"]
                    )
                elif snap["state"] == "preparing":
                    assert state in {"preparing", "failed", "unknown", "ready"}
                else:
                    assert state == snap["state"]
            if state == "not_started":
                assert out["generation"] == 0
            if state == "failed":
                assert out["generation"] > 0
            self.snapshots[course] = snap = out
            if state not in {"ready", "submitted"}:
                return

        if op == "reviewQuiz":
            record = self.receipts.get((course, actor, params["submission_id"]))
            if not record:
                return reject("NOT_FOUND", 404)
            assert status == 200 and out == record
            return
        if "paper_id" not in snap:
            assert body
            return reject("NOT_READY")
        paper = (course, snap["course_version"], snap["paper_id"])
        user = (*paper, actor)
        draft = self.drafts.setdefault(user, dict(revision=0, focus=None, answers=[]))
        if op == "readQuiz":
            if user in self.results:
                assert out == self.results[user]
                return
            assert out["state"] == "ready" and out["draft"] == draft
            questions = {q["question_id"]: q for q in out["questions"]}
            assert len(questions) == len(out["questions"])
            for q in questions.values():
                if "options" in q:
                    assert len({o["id"] for o in q["options"]}) == len(q["options"])
                    assert len({o["label"].strip() for o in q["options"]}) == len(
                        q["options"]
                    )
            assert self.papers.setdefault(paper, out["questions"]) == out["questions"]
            return
        if body["paper_id"] != paper[-1]:
            return reject("STALE_VERSION")
        if user in self.results:
            return reject("ALREADY_SUBMITTED")
        questions = {q["question_id"]: q for q in self.papers[paper]}
        if op == "saveQuiz":
            ids = set()
            assert body["focus"] is None or body["focus"] in questions
            for a in body["answers"]:
                qid = a["question_id"]
                assert qid in questions and qid not in ids
                ids.add(qid)
                if a["version"] != questions[qid]["version"]:
                    return reject("STALE_VERSION")
                answer(questions[qid], a["value"])
        if body["revision"] != draft["revision"]:
            return reject("DRAFT_CONFLICT")
        if op == "saveQuiz":
            assert status == 200 and out == dict(
                revision=draft["revision"] + 1,
                focus=body["focus"],
                answers=body["answers"],
            )
            self.drafts[user] = out
            return
        if not body["confirm_blanks"] and len(draft["answers"]) < len(questions):
            return reject("CONFIRM_BLANKS", 422)
        assert not pre and status == 200
        assert (out["course_id"], out["course_version"], out["paper_id"]) == paper
        assert out["generation"] == snap["generation"]
        review(out, questions, draft)
        self.results[user] = out
        receipt = (course, actor, out["submission_id"])
        assert receipt not in self.receipts
        self.receipts[receipt] = out


def validate(before, after):
    scenarios = {
        name: Scenario(name)
        for name in (
            "private",
            "shared",
            "designated",
            "replacement",
            "missing",
            "uncertain",
        )
    }
    for pre, cases in [(True, before), (False, after)]:
        for case in cases:
            scenarios[case["scenario"]].step(case, pre)
    private = scenarios["private"]
    assert {k[0] for k in private.results} == OWNERS.keys()
    assert {q["kind"] for qs in private.papers.values() for q in qs} == {
        "single",
        "multiple",
        "judge",
        "fill",
        "essay",
    }
    shared = scenarios["shared"].drafts
    assert {k[-1] for k in shared} == {"guest", "studentA"}
    assert len({k[:-1] for k in shared}) == 1
    assert len({json.dumps(v["answers"]) for v in shared.values()}) == 2
    assert scenarios["designated"].revoked


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O")
    from jsonschema import ValidationError
    from copy import deepcopy

    for schema in SCHEMAS.values():
        Draft202012Validator.check_schema(schema)
    before, after = read("before"), read("after")
    validate(before, after)

    def negative(mutation):
        pre, post = deepcopy(before), deepcopy(after)
        saves = [c for c in pre if c["method"] == "PUT" and c["status"] == 200]
        save = saves[0]
        if mutation == "revert":
            pre.append(deepcopy(pre[58]))
        elif mutation == "wrong_generation":
            pre[6]["response"]["generation"] = 1
        elif mutation == "draft_after_submit":
            cmd = deepcopy(save)
            cmd["headers"]["Idempotency-Key"] += "-late"
            post.append(cmd)
        elif mutation == "owner":
            post[3]["actor"] = "studentB"
        elif mutation == "course":
            save["body"]["course_id"] = "banker"
        elif mutation in ("version", "option", "single"):
            for obj in (save["body"], save["response"], pre[12]["response"]["draft"]):
                a = obj["answers"][0]
                if mutation == "version":
                    a["version"] += 1
                else:
                    a["value"] = ["z"] if mutation == "option" else ["a", "b"]
        elif mutation == "leak":
            pre[10]["response"]["questions"][0]["reference"] = "b"
        elif mutation == "receipt":
            post[3]["path"] += "-forged"
        elif mutation == "grade":
            post[0]["response"]["items"][0]["result"] = "correct"
        elif mutation == "duplicate":
            post[1]["headers"]["Idempotency-Key"] += "new"
        elif mutation == "regress":
            post[2] = pre[14]
        elif mutation == "generation":
            pre[6]["body"]["generation"] = 0
        elif mutation == "late":
            del pre[7]["discard"]
        elif mutation == "judge":
            pre[10]["response"]["questions"][1]["options"].append(
                dict(id="c", label="其他")
            )
        elif mutation == "blank":
            for x in (
                saves[1]["body"],
                saves[1]["response"],
                pre[14]["response"]["draft"],
            ):
                x["answers"][-1]["value"] = "   "
        elif mutation == "shared":
            pre[51]["response"]["draft"] = pre[49]["response"]["draft"]
        elif mutation == "revoked":
            pre[56]["status"] = 200
            pre[56]["response"] = pre[55]["response"]
        elif mutation == "wrong_error":
            pre[15]["response"]["code"] = "UNKNOWN_DISPATCH"
        elif mutation == "snapshot":
            pre[0]["response"]["course_version"] = "v1"
        elif mutation == "replay":
            pre[39]["response"]["revision"] = 3
        elif mutation == "key":
            pre[40]["status"] = 200
            pre[40]["response"] = save["response"]
        try:
            validate(pre, post)
        except (AssertionError, ValidationError):
            print("Rejected", mutation)
            return
        raise ValueError("Accepted " + mutation)

    for name in (
        "owner course version option single leak receipt grade duplicate regress "
        "generation late judge blank shared revoked wrong_error snapshot replay key "
        "revert wrong_generation draft_after_submit"
    ).split():
        negative(name)
    print(f"Validated {len(before)} pre-submit and {len(after)} post-submit cases")
