"""读取历史双路识别证据，并为现行识别调用提供通用 JSON 传输。"""
from __future__ import annotations

import hashlib
import json
import uuid

from app.models import ProcessingArtifact
from app.services.imports.mineru_snapshot import canonical_hash
from app.services.imports.recognition_review import NAMESPACE
from app.services.imports.stages.layout import _run_async
from app.services.settings.model_providers import get_model_http_gateway

MAX_BYTES = 32 * 1024 * 1024


def read_asset(db, job, ref, *, context=None):
    from app.services.imports.stages.extract import _artifact_bytes
    from app.services.imports.stages.prepare_pdf import ImportStageError
    from app.utils.errors import BusinessError, ErrorCode
    try:
        artifact_id = uuid.UUID(ref['artifact_id'])
        if context is not None:
            from app.services.imports.question_source_bundle_io import prefetch_artifacts, read_verified_artifact
            prefetch_artifacts(db, [artifact_id], context=context)
            artifact, file_rec = context.metadata[artifact_id]
            if artifact is None or artifact.import_job_id != job.id or file_rec is None:
                raise ValueError('source artifact owner mismatch')
            _artifact, _file, content = read_verified_artifact(
                db, job, artifact_id, expected_types={artifact.artifact_type},
                expected_file_types={file_rec.file_type}, max_bytes=MAX_BYTES,
                expected_sha=ref['sha256'], context=context,
            )
        else:
            artifact = db.get(ProcessingArtifact, artifact_id)
            if artifact is None or artifact.import_job_id != job.id:
                raise ValueError('source artifact owner mismatch')
            content = _artifact_bytes(db, artifact.id)
        if len(content) > MAX_BYTES or hashlib.sha256(content).hexdigest() != ref['sha256']:
            raise ValueError('source artifact digest mismatch')
        return content
    except (KeyError, TypeError, ValueError, ImportStageError):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, 'Recognition source asset verification failed') from None


def call_json(model, messages, *, purpose):
    """使用该识别动作的限流与备用审批规则发送 JSON 请求。"""
    async def call():
        from app.services.imports.stages.extract import _model_context
        payload = await get_model_http_gateway().chat(
            api_url=model.api_url, api_key=model.api_key, model=model.model_name,
            messages=messages, temperature=0, top_p=1, max_output_tokens=model.max_output_tokens,
            response_format='json_object', api_path=model.api_path, timeout_seconds=model.timeout_seconds,
            api_style=model.api_style, custom_headers=model.custom_headers,
            **({"thinking_level": model.thinking_level} if getattr(model, "thinking_level", None) else {}),
            context=_model_context(model, purpose),
        )
        # 保留收到的完整响应，即使截断/非 JSON；下游严格 schema 会拒绝，
        # 但证据不能因解析失败而消失，也不能把截断内容当作可用建议。
        try:
            choices = payload.get('choices') if isinstance(payload, dict) else None
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError('invalid model choices')
            if choices[0].get('finish_reason') not in (None, 'stop'):
                raise ValueError('truncated model response')
            if payload.get('status') in {'incomplete', 'failed'}:
                raise ValueError('incomplete model response')
            content = (choices[0].get('message') or {}).get('content')
            parsed = json.loads(content) if isinstance(content, str) else content
            if not isinstance(parsed, dict):
                raise ValueError('model response must be a JSON object')
            return parsed
        except (ValueError, TypeError, AttributeError):
            return {'invalid_response': payload}
    return _run_async(call())


def current_material(db, job, key, *, context=None):
    entry = ((job.stage_outputs or {}).get(NAMESPACE) or {}).get('questions', {}).get(key) or {}
    material = entry.get('material')
    if not isinstance(material, dict) or canonical_hash({k: v for k, v in material.items() if k != 'bundle_hash'}) != material.get('bundle_hash'):
        raise ValueError('recognition material digest mismatch')
    if entry.get('model_snapshot_hash') != canonical_hash(job.stage_inputs[NAMESPACE]):
        raise ValueError('frozen model identity changed')
    if material.get('source_edition') != job.stage_inputs.get('source_edition') or material.get('source_url') != job.stage_inputs.get('source_url'):
        raise ValueError('frozen source identity changed')
    if material['origin'] != 'zjw':
        regions = (job.stage_outputs or {}).get('regions') or {}
        if regions.get('revision') != material['region_revision'] or regions.get('confirmed_revision') != material['region_revision']:
            raise ValueError('recognition source revision changed')
        if material['origin'] == 'mineru':
            from app.services.imports.stages.extract import _load_confirmed_bundle
            if context is not None:
                # recognition 冻结身份参与纯证明键；不缓存材料正文或用户身份。
                context.identity_evidence['recognition'] = {
                    'material_sha': canonical_hash(material),
                    'origin': material['origin'], 'origin_hash': material['origin_hash'],
                    'model_snapshot_hash': entry.get('model_snapshot_hash'),
                    'source_edition': material.get('source_edition'),
                    'source_url': material.get('source_url'),
                }
            _load_confirmed_bundle(db, job, key, material['origin_hash'], **({'context': context} if context is not None else {}))
        elif (regions.get('crops') or {}).get(key) != material['origin_crop']:
            raise ValueError('recognition source crop changed')
    return material
