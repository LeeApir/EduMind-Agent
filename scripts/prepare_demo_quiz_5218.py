"""Render a private companion launcher. This command only reads and writes files."""

import argparse
import ast
import re
from hashlib import sha256
from pathlib import Path


def replace_once(source: str, old: str, new: str) -> str:
    if source.count(old) != 1:
        raise ValueError("Unrecognized continuation launcher source")
    return source.replace(old, new, 1)


def render_live(
    source: str, scope: Path, *, home: bool = False, practice: bool = False, evaluation: bool = False,
) -> str:
    source = replace_once(
        source,
        "app.router.lifespan_context=continuation_only\n",
        "app.router.lifespan_context=continuation_only\n"
        "from app.services.demo_quiz_launch import attach_demo_quiz\n"
        f"demo_quiz_scope=attach_demo_quiz(app,{str(scope)!r},provider,MODEL,sending,worker_context)\n",
    )
    source = replace_once(
        source,
        "        if not allowed_write:\n",
        "        if not allowed_write and not demo_quiz_scope.permits_path(request):\n",
    )
    if home:
        source = render_home(source, scope)
    if practice:
        if not home:
            raise ValueError("The practice companion requires the home launcher")
        source = render_practice(source, scope)
    if evaluation:
        if not practice:
            raise ValueError("Evaluation requires the practice companion")
        source = replace_once(
            source, "app.state.demo_quiz_scope=demo_quiz_scope\n",
            "app.state.demo_quiz_scope=demo_quiz_scope\n"
            "from app.services.demo_evaluation_launch import attach_demo_evaluation\n"
            f"attach_demo_evaluation(app,{str(scope.with_name('evaluation.json'))!r},home.owner,"
            "authorization,provider,sending,worker_context)\n",
        )
    ast.parse(source)
    return source


def render_practice(source: str, scope: Path) -> str:
    """Add practice to the existing home and free-write gates."""
    source = replace_once(
        source, "app.state.demo_home=home\n",
        "app.state.demo_home=home\n"
        "from app.services.demo_practice_launch import attach_demo_practice, permits_generation_path\n"
        f"attach_demo_practice(app,{str(scope.with_name('practice.json'))!r},home.owner,"
        "authorization,provider,sending,worker_context)\n",
    )
    source = replace_once(
        source,
        "and not await demo_quiz_scope.permits_home_path(request)):",
        "and not await demo_quiz_scope.permits_home_path(request)\n"
        "                and not permits_generation_path(request)):",
    )
    return source


def render_home(source: str, scope: Path) -> str:
    """Extend the original guarded launcher, keeping its DNS, HTTP and legacy gates."""
    source = replace_once(
        source, "from config import *\n",
        f"""from config import *
structured=Path({str(scope.with_name("structured.json"))!r})
if structured.exists() or structured.is_symlink():
    if structured.is_symlink() or not structured.is_file():
        raise ValueError("Expected a private structured capability file")
    info=structured.stat()
    if info.st_mode & 0o077 or info.st_size>65536:
        raise ValueError("Expected a private bounded structured capability file")
    os.environ["EDUMIND_DEMO_QUIZ_OUTPUT_CAPABILITIES"]=structured.read_text(encoding="utf-8")
""",
    )
    source = replace_once(
        source,
        "    kwargs['prepare_quiz']=False\n    return await save_classroom(*args,**kwargs)",
        "    return await home.publish(save_classroom,*args,**kwargs)",
    )
    start = source.index("            permit=allowed.get((receipt['job_id'],branch))")
    end = source.index("        token=sending.set(True)", start)
    historical = source[start:end]
    source = replace_once(
        source,
        historical,
        "            if receipt['job_id'] in legacy_jobs:\n"
        + "".join("    " + line for line in historical.splitlines(keepends=True))
        + """            else:
                job=await db.get(Job,receipt['job_id'])
                if (job is None or receipt['owner_id']!=home.owner
                    or receipt['plan_revision']!=max(1,job.plan_revision)):
                    raise unavailable()
                await home.authorize_send(db,job,receipt)
""",
    )
    source = replace_once(
        source,
        """                    await dispatch_next(sessions,'classroom')
                    await dispatch_next(sessions,'handout')""",
        """                    for branch in ('classroom','handout'):
                        jobs=DemoJobs(home.owner,[p.job for p in permits if p.branch==branch],
                                      home.binding())
                        await dispatch_next(sessions,branch,demo=jobs)""",
    )
    source = replace_once(
        source,
        "auth_writes={",
        f"""from app.services.course_protocol import DemoJobs
from app.services.demo_home import DemoHome
from dataclasses import replace
from uuid import UUID
home=DemoHome(Path({str(scope.with_name("home.json"))!r}),demo_quiz_scope.owner,authorization,MODEL)
legacy_jobs=list({{p.job for p in permits}})
if any(p.owner!=home.owner for p in permits):
    raise ValueError("Demo owner mismatch")
app.state.demo_home=home
demo_quiz_scope=replace(demo_quiz_scope,home=home)
app.state.demo_quiz_scope=demo_quiz_scope
auth_writes={{""",
    )
    source = replace_once(
        source,
        "JSONResponse({'mode':'dynamic'},",
        "JSONResponse({'mode':'dynamic','om_generation_available':"
        "await home.available(request,creating=True)},",
    )
    source = replace_once(
        source,
        "        if not allowed_write and not demo_quiz_scope.permits_path(request):",
        """        if request.method=='POST' and path=='/api/om-course-jobs':
            allowed_write=await home.available(request)
        if request.method=='POST' and re.fullmatch(
                r'/api/om-course-jobs/[0-9a-f-]{36}/(resume|handout/retry)',path
        ) and not allowed_write and await home.available(request):
            async with request.state.database_runtime.factory() as db:
                allowed_write=await home.active_course(db,UUID(path.split('/')[3]))
        if (not allowed_write and not demo_quiz_scope.permits_path(request)
                and not await demo_quiz_scope.permits_home_path(request)):""",
    )
    return source


def render_launch(
    source: str, directory: Path, predecessor: Path, *, predecessor_digest: str | None = None,
) -> str:
    if not predecessor.is_absolute() or predecessor.is_symlink():
        raise ValueError("Expected an absolute, non-symlink predecessor")
    digest = predecessor_digest or sha256(source.encode()).hexdigest()
    if sha256(predecessor.read_bytes()).hexdigest() != digest:
        raise ValueError("Predecessor source mismatch")
    old = re.findall(
        r"^ assert listener\(8198\)==pid and capture\('ps','-p',str\(pid\),'-o','args='\)"
        r"\.endswith\(str\(Path\('[^'\n]+'\)\)\+' run'\)$",
        source,
        re.MULTILINE,
    )
    if len(old) != 1:
        raise ValueError("Unrecognized predecessor guard")
    source = replace_once(
        source,
        old[0],
        (
            " def verify_predecessor():\n"
            "  from hashlib import sha256\n"
            f"  predecessor=Path({str(predecessor)!r})\n"
            "  args=capture('ps','-p',str(pid),'-o','args=').strip()\n"
            "  if (listener(8198)!=pid or predecessor.is_symlink()\n"
            f"      or sha256(predecessor.read_bytes()).hexdigest()!={digest!r}\n"
            "      or not args.endswith(' '+str(predecessor)+' run')):\n"
            "   raise RuntimeError('Unexpected predecessor')\n"
            " verify_predecessor()"
        ),
    )
    source = replace_once(
        source,
        " verify_predecessor()\n",
        " verify_predecessor()\n"
        " if any(Path(__file__).with_name(name).exists()\n"
        "        for name in ('scope.enabled','home.enabled','practice.enabled','evaluation.enabled')):\n"
        "  raise RuntimeError('Keep quiz dispatch disabled during preflight and switch')\n",
    )

    source = replace_once(
        source,
        "  assert listener(8198)==pid\n  os.kill(pid,signal.SIGTERM)",
        "  verify_predecessor()\n  os.kill(pid,signal.SIGTERM)",
    )
    source = replace_once(
        source,
        "sys.path[:0]=[str(D),str(L)]\n",
        f"sys.path[:0]=[{str(directory)!r},str(D),str(L)]\n",
    )
    ast.parse(source)
    return source


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", action="store_true", help="Render the optional scoped home gate")
    parser.add_argument("--practice", action="store_true", help="Render the on-demand practice gate")
    parser.add_argument("--evaluation", action="store_true", help="Attach the scoped evaluation worker")
    parser.add_argument("--live", type=Path, required=True)
    parser.add_argument("--launch", type=Path, required=True)
    parser.add_argument("--live-sha256", required=True)
    parser.add_argument("--launch-sha256", required=True)
    parser.add_argument("--predecessor", type=Path)
    parser.add_argument("--predecessor-sha256")
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output
    if (
        not output.is_absolute()
        or output.exists()
        or len(args.revision) != 40
        or any(c not in "0123456789abcdef" for c in args.revision)
    ):
        parser.error("Use a new private absolute output directory and a full Git revision")
    live, launch = args.live.read_bytes(), args.launch.read_bytes()
    if (
        sha256(live).hexdigest() != args.live_sha256
        or sha256(launch).hexdigest() != args.launch_sha256
    ):
        parser.error("The continuation launcher does not match the reviewed hashes")
    modified = render_live(live.decode(), output / "scope.json", home=args.home, practice=args.practice, evaluation=args.evaluation)
    if bool(args.predecessor) != bool(args.predecessor_sha256):
        parser.error("Supply both the predecessor path and its reviewed hash")
    companion = render_launch(
        launch.decode(), output, args.predecessor or args.launch,
        predecessor_digest=args.predecessor_sha256,
    )
    output.mkdir(mode=0o700)
    (output / "live.py").write_text(modified, encoding="utf-8")
    (output / "launch.py").write_text(companion, encoding="utf-8")
    (output / "rev2").write_text(args.revision + "\n", encoding="utf-8")
    print("Private companion prepared. No scope, activation file, server or database changed.")


if __name__ == "__main__":
    main()
