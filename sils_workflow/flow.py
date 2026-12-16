"""Offline handoff between Japanese SILS objectives, local Pi/Qwen and native Silver steps."""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from . import native_procedure as native
from . import native_surface as surface
from .evidence import digest, dump, load
from .evidence_walk import chronological
from .local_procedure import PACKET as DESIGN, new_private
from .native_procedure import NativeCheckError, need, seal, sealed

LINK = "sils-workflow.native-handoff/1"


def prepare_surface(args):
    need(surface.has_id(load(args.design), {DESIGN}), "use the current local_procedure design packet")
    counts = surface.pack(args)
    return {**counts, "status": "NEEDS_SURFACE_RESPONSE"}


def boundary_ready(req):
    if req["state"] == "CURRENT_ROLE_PROVED":
        return len(req["runtime_paths"]) == 1
    return req["state"] in {"MODIFY_PROPOSAL_ONLY", "TARGET_EXPORT_FOUND_NEEDS_FORM_OR_RUNTIME"} and bool(req["export"])


def prepare_native(args):
    design, first = load(args.design), load(args.surface / "packet.json")
    need(surface.has_id(design, {DESIGN}) and first["design_packet_id"] == design["packet_id"],
         "the surface response must belong to this design")
    new_private(args.out, args.interface_root)
    args.surface_handoff = args.out / "semantic"
    args.surface_prompt = args.surface / "prompt.txt"
    counts = surface.check(argparse.Namespace(
        packet=args.surface / "packet.json", prompt=args.surface_prompt,
        reply=args.reply, receipt=args.receipt, out=args.surface_handoff))
    semantic = load(args.surface_handoff / "semantic.json")
    walk = design.get("evidence_walk")
    if walk:
        chronological([*walk["responses"], semantic["generation_receipt"]])
    context = design.get("context_candidates")
    if context:
        chronological([*context["responses"], semantic["generation_receipt"]])
    bindings = load(args.surface_handoff / "binding-needs.json")
    required = bindings["requirements"]
    counts.update(testability=design["testability"], packets=0,
                  missing_bindings=sum(not boundary_ready(req) for req in required))

    # Empty SBS or an unbound project must not suppress the independently derived design case.
    if semantic["semantic_state"] != "DERIVED_FROM_DESIGN" or semantic["scope"] == "UNRESOLVED":
        return dict(counts, status="NEEDS_DESIGN_EVIDENCE")
    if design.get("stage2_testability") == "NOT_TESTABLE" or design.get("exclusion"):
        return dict(counts, status="REVIEW_MODEL_EXCLUSION")
    if "modify_path" in bindings:
        counts["modify_path"] = bindings["modify_path"]["state"]
    if counts["missing_bindings"] or ("modify_path" in counts and counts["modify_path"] != "CURRENT_ROLE_PROVED"):
        return dict(counts, status="NEEDS_BOUNDARY_EVIDENCE")
    # No modify example is needed when every role has already been demonstrated on
    # this bench. Keep the model's original diagnostic in semantic.json regardless.
    gaps = set(semantic["gaps"])
    if ("modify_path" not in bindings and bindings["capability"] == "ALL_LISTED_ROLES_PROVED"
            and not bindings["reference_shape_sha256"]):
        gaps.discard("NO_MODIFY_FORMS_PROVEN")
    if gaps:
        return dict(counts, status="REVIEW_SEMANTIC_GAPS")
    if design.get("basis") != "VERIFIED_MATRIX_PAIR" or not (args.matrix and args.field_handoff):
        return dict(counts, status="NEEDS_MATRIX_HANDOFF")
    if not args.capture:
        return dict(counts, status="NEEDS_TARGET_CAPTURE")

    packet, prompt = native.prepare_packet(args)
    need(packet.get("row_binding") and packet.get("semantic_handoff"), "missing objective or semantic handoff")
    if packet["target_existing_steps"] != native.BLANK:
        return dict(counts, status="EXISTING_NATIVE_STEPS_PROTECTED")
    matrix = load(args.matrix)
    row, = [r for r in matrix["rows"] if r["objective_id"] == design["objective_id"]]
    if (row["review_state"] != "TEXT_CHECKED" or "UNRESOLVED_TEXT_FINDINGS" in row["reason_codes"]
            or matrix["changed_source_files"] or matrix["integrity_sha256"] != packet["row_binding"]["matrix_sha256"]):
        return dict(counts, status="REVIEW_OBJECTIVE_OR_SOURCE")
    # The design manifest and target manifest have different project identities. Never
    # promote an export from another setup merely because the same path appears in it.
    def key(record):
        return digest({k: v for k, v in record.items() if k != "id"})

    available = {key(record) for record in surface.exports(packet["interface_evidence"])}
    need(all(not req["export"] or key(req["export"]) in available for req in required),
         "reopen the same engineering export for the target project")
    need(not any(Path(e["path"]).suffix.lower() == ".sbs" or e["sha256"] == bindings["reference_shape_sha256"]
                 for e in packet["interface_evidence"]), "SBS examples supply grammar only")
    counts.update(native.write_packet(args.out, packet, prompt))
    dump(args.out / "handoff.json", seal({
        "schema": LINK, "packet_id": packet["packet_id"], "semantic_sha256": semantic["sha256"],
        "bindings_sha256": bindings["sha256"], "capability": bindings["capability"],
        **({"evidence_walk": walk} if walk else {}),
        **({"context_responses": context["responses"]} if context else {}),
    }))
    return dict(counts, status="NEEDS_NATIVE_RESPONSE")


def check_native(args):
    link = sealed(load(args.native / "handoff.json"), LINK)
    semantic = sealed(load(args.native / "semantic/semantic.json"), surface.SEMANTIC)
    bindings = sealed(load(args.native / "semantic/binding-needs.json"), surface.BINDINGS)
    packet = load(args.native / "packet.json")
    h = packet.get("semantic_handoff") or {}
    need(link["packet_id"] == packet["packet_id"] and packet.get("row_binding")
         and link["semantic_sha256"] == h.get("semantic_sha256") == semantic["sha256"] == bindings["semantic_sha256"]
         and link["bindings_sha256"] == h.get("bindings_sha256") == bindings["sha256"],
         "native prompt and checked semantic handoff do not match")
    receipt = load(args.receipt)
    need(semantic["generation_receipt"]["response_id"] != receipt["response_id"],
         "surface and native generation require distinct local responses")
    if "evidence_walk" in link:
        chronological([*link["evidence_walk"]["responses"], semantic["generation_receipt"], receipt])
    if "context_responses" in link:
        chronological([*link["context_responses"], semantic["generation_receipt"], receipt])
    report = native.check(argparse.Namespace(
        capture=args.capture, packet=args.native / "packet.json", prompt=args.native / "prompt.txt",
        reply=args.reply, receipt=args.receipt, plan_dependencies=True, out=args.out))
    return dict(report, capability=bindings["capability"], testability=packet["current_testability"])


def verify_native(args):
    result = sealed(load(args.checked / "result.json"), native.READY)
    patch = load(args.checked / "case.patch.json")
    need(set(patch) == {"version", "changes"} and type(patch["version"]) is int
         and patch["version"] == result["expected_version"] and set(patch["changes"]) == {"steps"}
         and isinstance(patch["changes"]["steps"], str)
         and digest(native.entry(patch["changes"]["steps"])) == result["native_sha256"],
         "expected the checked steps-only versioned patch")
    return native.verify(argparse.Namespace(
        before=args.before, after=args.after, result=args.checked / "result.json"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)

    def command(name, action, help_text, required, optional=()):
        cmd = sub.add_parser(name, help=help_text)
        cmd.set_defaults(action=action)
        for field in (*required, *optional):
            cmd.add_argument("--" + field, type=Path, required=field in required)
        return cmd

    interface = ("interface-root", "interface-manifest")
    first = command("surface", prepare_surface, "Prepare local Qwen input, including when SBS is empty",
                    ("design", "out"), ("sbs-shape", *interface))
    surface.modify.options(first)
    first.set_defaults(native_packet=None)
    command("native", prepare_native, "Check the first response; release the second prompt only for a linked target",
            ("design", "surface", "reply", "receipt", "out"), ("matrix", "field-handoff", "capture", "deployed-sbs", "modified-access", "probe-receipt", *interface))
    command("check", check_native, "Check the second response and plan missing dependencies or a steps-only PATCH",
            ("native", "capture", "reply", "receipt", "out"))
    command("verify", verify_native, "Verify fresh CLI readback against the checked version and document",
            ("before", "after", "checked"))
    args = parser.parse_args(argv)
    try:
        print(json.dumps(dict(args.action(args), platform_writes=0, sbs_writes=0, run=False), sort_keys=True))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError, RecursionError, csv.Error, ImportError) as exc:
        label = str(exc) if isinstance(exc, NativeCheckError) else type(exc).__name__
        parser.exit(1, f"sils-flow: {label}\n")


if __name__ == "__main__":
    main()
