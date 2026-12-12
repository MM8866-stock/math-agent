"""仅供运维在 MinerU 确认未受理后解除一次未知预占。不会排队或发起上传。"""

import argparse
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.database import SyncSessionLocal  # noqa: E402
from app.models import AuditEvent, ImportJob  # noqa: E402
from app.services.zjw.solution_batches import confirm_not_submitted  # noqa: E402
from app.utils.errors import BusinessError  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("job_id", type=UUID)
    parser.add_argument("--fingerprint", required=True, help="失败记录中的解析批次指纹")
    parser.add_argument("--attempt", required=True, type=int, help="本次未知预占的序号")
    parser.add_argument(
        "--confirm-not-submitted", required=True, action="store_true",
        help="已在上游确认该次上传未被受理，允许下次重试使用剩余预算",
    )
    args = parser.parse_args()
    with SyncSessionLocal.begin() as db:
        job = db.get(ImportJob, args.job_id, with_for_update=True)
        if job is None:
            parser.error("找不到该导入任务")
        try:
            confirm_not_submitted(job, fingerprint=args.fingerprint, expected_attempt=args.attempt)
        except BusinessError as exc:
            parser.error(exc.message)
        db.add(AuditEvent(
            entity_type="import_job", entity_id=job.id, import_job_id=job.id, paper_id=job.paper_id,
            action="import.solution_upload_confirmed_unsubmitted", actor_role="operator",
            evidence={"fingerprint": args.fingerprint, "attempt": args.attempt},
        ))
    sys.stdout.write("已登记上游未受理的确认。尚未发起上传，请从原任务或原清单条目重试。\n")


if __name__ == "__main__":
    main()
