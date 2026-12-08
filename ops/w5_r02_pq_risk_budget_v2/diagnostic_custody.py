"""Repair the launch-only abbreviated manifest pin using the original R09 claim."""
from argparse import ArgumentParser
from pathlib import Path

import run

R09_CLAIM_SHA = '681228a78b49907a7d884cf9d0fa3f9f6ed44200bdcb1155ee1f6a6b55b0f6aa'
R09_RECEIPT_SHA = 'de52996f9fc648f4f3432ebf484192efcdfb0d92b3afeda9011c8d6f0fcf5ebc'
CORRECTION = 'DIAGNOSTIC_MANIFEST_PIN_CORRECTION.json'


def launch_verified(root):
    lock_path = root / 'is' / run.LOCK
    lock_sha = run.digest(lock_path)
    run.validate_review(root / 'control/PRE_DIAGNOSTIC_REVIEW.json', lock_sha)
    if (root / 'diag' / 'ATTEMPT_USED.json').exists():
        raise ValueError('DIAGNOSTIC_ATTEMPT_ALREADY_SPENT')
    sources = run.SourcePaths(**{key: Path(path) for key, path in run.json_read(root / run.BINDINGS).items()})
    original = run.pin(sources.r09 / 'oos/OOS_ATTEMPT_USED.json', R09_CLAIM_SHA)
    seal = run.pin(sources.r09 / 'oos/OOS_RECEIPT.json', R09_RECEIPT_SHA)
    expected = original['manifest_sha256']
    if (original['lock_sha256'] != run.FROZEN_SHA or seal['lock_sha256'] != run.FROZEN_SHA
            or original['attempt'] != 1 or seal['completed_passes'] != 1
            or len(expected) != 64 or len(run.DIAG_MANIFEST_SHA) != 61
            or run.DIAG_MANIFEST_SHA != expected[:22] + expected[25:]):
        raise ValueError('R09_CUSTODY_CORRECTION_NOT_VERIFIED')
    run.pin(sources.diagnostic_manifest, expected)
    run.write(root / 'control' / CORRECTION, dict(
        status='PASS', lock_sha256=lock_sha, recorded_at=run.now(),
        erroneous_launcher_literal=run.DIAG_MANIFEST_SHA, manifest_sha256=expected,
        R09_attempt_claim_sha256=R09_CLAIM_SHA, R09_success_receipt_sha256=R09_RECEIPT_SHA,
        correction_source_sha256=run.digest(Path(__file__)), prior_attempt_claims=0,
        impact='Repair truncated transcribed fingerprint only; keep all IS source bytes and lock',
    ))
    # Only the caller's manifest pin is corrected. The sandbox reuses the exact frozen worker.
    run.DIAG_MANIFEST_SHA = expected
    run.launch(root, sources)


if __name__ == '__main__':
    parser = ArgumentParser()
    parser.add_argument('--root', type=Path, required=True)
    launch_verified(parser.parse_args().root)
