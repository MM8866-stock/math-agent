#!/usr/bin/env python3
"""Inspect a local interview sample manifest without calling models or writing files.

Usage: evaluate_interview_samples.py --manifest PATH --output-dir PATH --dry-run

Version 1 uses the T2 fixture manifest fields. Question counts are declarations,
not independently verified ground truth. Source and license text are required,
but neither constitutes verified authorization. This preparation-only slice has
no authorization verification protocol and cannot establish real-evaluation
readiness. Non-dry-run operation is intentionally unavailable, including when
both paid-call flags are present; future model integration requires separate
approval and implementation. During dry-run, output_dir_checked is false: the
required output directory is neither checked nor written. Future execution must
validate the output directory separately. Sample symlinks are rejected,
including symlinks that would resolve inside the manifest directory. The
same PDF bytes cannot be counted twice, even under different paths or IDs.
Sample bytes must start with %PDF-; the signature is not a parse check or a
verification of declared pages, provenance, or rights.
"""

import argparse
import hashlib
import json
import math
import os
import stat
import sys
from pathlib import Path, PurePosixPath


class InputError(Exception):
    """A safe, non-sensitive diagnostic for an invalid input."""


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's message can include user-supplied values or paths.
        raise InputError("invalid command-line arguments; use --help for usage")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError("manifest: duplicate JSON object key")
        result[key] = value
    return result


def reject_constant(_value):
    raise InputError("manifest: non-finite JSON number")


def load_manifest(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise InputError("manifest: must be a regular local file")
            raw = stream.read()
    except OSError:
        raise InputError("manifest: cannot read local file") from None
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object,
                          parse_constant=reject_constant)
    except UnicodeDecodeError:
        raise InputError("manifest: invalid UTF-8") from None
    except json.JSONDecodeError as exc:
        raise InputError(f"manifest: invalid JSON at line {exc.lineno}, column {exc.colno}") from None
    except RecursionError:
        raise InputError("manifest: JSON nesting too deep") from None


def required_text(obj, key, where):
    value = obj.get(key)
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{where}.{key}: expected nonempty string")
    return value


def safe_pdf_hash(base_fd, filename, where):
    # Component-wise openat prevents symlink replacement or escape between a
    # path check and the read. Reject all symlinks, not just outward ones.
    if ("\\" in filename or "\x00" in filename or filename.startswith("/")
            or any(part in ("", ".", "..") for part in filename.split("/"))):
        raise InputError(f"{where}.file: expected a relative path without traversal")
    parts = PurePosixPath(filename).parts
    if not parts or not parts[-1].lower().endswith(".pdf"):
        raise InputError(f"{where}.file: expected a PDF path")
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "O_DIRECTORY"):
        raise InputError("platform: secure local path traversal is unavailable")
    directory = os.dup(base_fd)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise InputError(f"{where}.file: expected a regular PDF file")
            signature = stream.read(5)
            if signature != b"%PDF-":
                raise InputError(f"{where}.file: expected PDF signature at byte zero")
            digest = hashlib.sha256(signature)
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
            return digest.hexdigest()
    except (OSError, ValueError):
        raise InputError(f"{where}.file: cannot safely open PDF within manifest directory") from None
    finally:
        os.close(directory)


def inspect(manifest, manifest_path):
    if not isinstance(manifest, dict) or type(manifest.get("version")) is not int or manifest["version"] != 1:
        raise InputError("manifest.version: expected integer 1")
    samples = manifest.get("samples")
    if not isinstance(samples, list):
        raise InputError("manifest.samples: expected array")
    try:
        base_fd = os.open(Path(manifest_path).absolute().parent, os.O_RDONLY | os.O_DIRECTORY)
    except (OSError, ValueError):
        raise InputError("manifest: cannot open parent directory") from None
    ids = set()
    seen_digests = set()
    declared_questions = 0
    declared_synthetic = 0
    try:
        for index, sample in enumerate(samples):
            where = f"manifest.samples[{index}]"
            if not isinstance(sample, dict):
                raise InputError(f"{where}: expected object")
            sample_id = required_text(sample, "id", where)
            if sample_id in ids:
                raise InputError(f"{where}.id: duplicate sample ID")
            ids.add(sample_id)
            filename = required_text(sample, "file", where)
            expected_hash = required_text(sample, "sha256", where)
            if len(expected_hash) != 64 or any(c not in "0123456789abcdefABCDEF" for c in expected_hash):
                raise InputError(f"{where}.sha256: expected 64 hexadecimal characters")
            for key in ("pages", "question_count"):
                if type(sample.get(key)) is not int or sample[key] <= 0:
                    raise InputError(f"{where}.{key}: expected positive integer")
            for key in ("category", "source", "license", "expected"):
                required_text(sample, key, where)
            if "synthetic" in sample["source"].casefold() or sample_id.casefold().startswith("synthetic-"):
                declared_synthetic += 1
            verified_hash = safe_pdf_hash(base_fd, filename, where)
            if verified_hash != expected_hash.lower():
                raise InputError(f"{where}.sha256: PDF digest mismatch")
            if verified_hash in seen_digests:
                raise InputError(f"{where}.sha256: duplicate PDF content")
            seen_digests.add(verified_hash)
            declared_questions += sample["question_count"]
    finally:
        os.close(base_fd)
    sample_count = len(samples)
    sample_target = 8 <= sample_count <= 12
    question_target = declared_questions >= 60
    return {
        "version": 1,
        "mode": "dry-run",
        "output_dir_checked": False,
        "valid": True,
        "sample_count": sample_count,
        "declared_question_count": declared_questions,
        "synthetic_indicators": {"samples_marked_synthetic": declared_synthetic,
                                 "classification": "heuristic declarations only; provenance unverified"},
        "question_count_basis": "manifest declarations; not checked against human ground truth",
        "targets": {"sample_count_8_to_12": sample_target,
                    "question_count_at_least_60": question_target,
                    "met": sample_target and question_target},
        "authorization": {"status": "unverified", "verified_sample_count": 0,
                          "reason": "Source and license text are not independently verified authorization."},
        "real_evaluation_ready": False,
        "readiness_reason": "Authorization and real-world provenance have not been verified; no model evaluation was run.",
        "scope": "Preparation only; sample counts do not measure model quality.",
    }


def main(argv=None):
    parser = JsonArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--allow-paid-calls", action="store_true")
    parser.add_argument("--max-cost-cny", type=float)
    try:
        args = parser.parse_args(argv)
        if not args.dry_run:
            raise InputError("non-dry-run is unavailable; model calls require separate approval and implementation")
        if args.max_cost_cny is not None and (not math.isfinite(args.max_cost_cny) or args.max_cost_cny < 0):
            raise InputError("--max-cost-cny: expected a nonnegative finite number")
        result = inspect(load_manifest(args.manifest), args.manifest)
        print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        return 0
    except InputError as exc:
        print(json.dumps({"version": 1, "valid": False, "error": str(exc)}, ensure_ascii=True))
        return 1
    except (OSError, ValueError):
        print(json.dumps({"version": 1, "valid": False, "error": "cannot safely read input"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
