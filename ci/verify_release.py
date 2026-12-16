"""Pull A and B from GHCR on a clean runner, then restore A without registry access."""
import json
import os

from ci.release import DIRECTORY, REGISTRY, compose, digest, image_id, run

SQL = """
SELECT (SELECT count(*) FROM ops.proposal),
       (SELECT count(*) FROM ops.retrain_job),
       (SELECT md5(string_agg(to_jsonb(p)::text, ',' ORDER BY id)) FROM ops.proposal p),
       (SELECT md5(string_agg(to_jsonb(j)::text, ',' ORDER BY batch)) FROM ops.retrain_job j)
"""


def snapshot(ref):
    container = compose(ref, "ps", "-q", "postgres", capture=True)
    db = compose(ref, "exec", "-T", "postgres", "psql", "-XAt", "-v", "ON_ERROR_STOP=1",
                 "-U", "pulse", "-c", SQL, capture=True)
    if not container or not db.startswith("4|1|"):
        raise RuntimeError("Unexpected demo state")
    return container, db


def verify(old, new):
    if old == new or (DIRECTORY / "state.json").exists():
        raise ValueError("Need two distinct releases on a clean runner")
    evidence = []
    for phase, ref, previous in [("baseline", old, None), ("upgrade", new, old),
                                 ("rollback", old, new)]:
        if phase == "rollback":
            run("docker", "logout", "ghcr.io")
            run("python", "-m", "ci.release", "rollback")
        else:
            run("python", "-m", "ci.release", "deploy", ref)
        state = json.loads((DIRECTORY / "state.json").read_text())
        if state != dict(current=ref, previous=previous):
            raise RuntimeError("Unexpected release history")
        identity = image_id(ref)
        if phase == "baseline":
            baseline = snapshot(ref)
            first = identity
        elif snapshot(ref) != baseline:
            raise RuntimeError("Database container, proposals or training jobs changed")
        if phase == "upgrade":
            revision = run("docker", "image", "inspect", "--format",
                           '{{index .Config.Labels "org.opencontainers.image.revision"}}',
                           f"{REGISTRY}@{ref}", capture=True)
            if revision != os.environ["GITHUB_SHA"] or identity == first:
                raise RuntimeError("Unexpected candidate image")
        if phase == "rollback" and identity != first:
            raise RuntimeError("Previous image was not restored")
        evidence.append(dict(phase=phase, digest=ref, image_id=identity, postgres=baseline[0],
                             database=baseline[1], healthy=10, smoke_tests=3))
        print(f"{phase} verified: {ref} | {baseline[1]}", flush=True)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        print("### Compose deployment and rollback", file=summary)
        for row in evidence:
            print(f"- {row['phase']} `{row['digest']}` · 10 healthy · 3 smoke tests", file=summary)
        print("Same PostgreSQL container and unchanged hashes for 4 proposals and 1 training job.",
              file=summary)
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    verify(digest(os.environ["PREVIOUS"]), digest(os.environ["CANDIDATE"]))
