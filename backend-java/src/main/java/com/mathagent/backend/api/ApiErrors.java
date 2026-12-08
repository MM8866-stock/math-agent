/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ApiErrors.java）。 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.AssetAccessService;
import com.mathagent.backend.application.BatchReviewService;
import com.mathagent.backend.application.CandidateReviewService;
import com.mathagent.backend.application.ModelBindingService;
import com.mathagent.backend.application.ModelBindingWriteService;
import com.mathagent.backend.application.ModelPriceService;
import com.mathagent.backend.application.ModelProviderService;
import com.mathagent.backend.application.ModelProviderWriteService;
import com.mathagent.backend.application.ModelUsageService;
import com.mathagent.backend.application.PaperDeletionService;
import com.mathagent.backend.application.PaperEditService;
import com.mathagent.backend.application.PaperService;
import com.mathagent.backend.application.ProcessPolicyService;
import com.mathagent.backend.application.QuestionDeletionService;
import com.mathagent.backend.application.QuestionEditService;
import com.mathagent.backend.application.QuestionQueryService;
import com.mathagent.backend.application.ReviewPolicyService;
import com.mathagent.backend.application.ReviewQueryService;
import com.mathagent.backend.domain.ProviderCreateInput;
import com.mathagent.backend.domain.QuestionFigures;
import com.mathagent.backend.integration.outbound.ProviderTargets;
import com.mathagent.backend.integration.python.RpcFailure;
import com.mathagent.backend.security.InvalidTokenException;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.servlet.resource.NoResourceFoundException;

/** 全局异常映射：把应用异常统一翻译为与 Python 入口一致的错误响应。 */
@RestControllerAdvice
public class ApiErrors {
  /** 试卷不存在：返回 404 RESOURCE_NOT_FOUND。 */
  @ExceptionHandler(PaperService.PaperNotFound.class)
  ResponseEntity<Map<String, Object>> notFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Paper not found", null));
  }

  /** 标准 PDF 不可用（未关联、文件行缺失或路径越界）：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.StandardPdfNotFound.class)
  ResponseEntity<Map<String, Object>> standardPdfNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Paper standard PDF not found", null));
  }

  /** 资产字节与授权时记录的不一致：与 Python 的版本冲突同码。 */
  @ExceptionHandler(AssetAccessService.VersionConflict.class)
  ResponseEntity<Map<String, Object>> assetVersionConflict() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT", "Asset content does not match the expected version", null));
  }

  /** 平台不具备安全打开能力：失败关闭，返回 503 而不是用普通读取顶上。 */
  @ExceptionHandler(AssetAccessService.StorageUnavailable.class)
  ResponseEntity<Map<String, Object>> storageUnavailable() {
    return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
        .body(
            ErrorResponses.body("STORAGE_UNAVAILABLE", "Secure storage access unavailable", null));
  }

  /** 题图不可用（未关联、类型不符或不是图片）：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.QuestionFigureNotFound.class)
  ResponseEntity<Map<String, Object>> questionFigureNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Question figure not found", null));
  }

  /** 题图来源或字节与授权时记录不符：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.QuestionFigureVerificationFailed.class)
  ResponseEntity<Map<String, Object>> questionFigureVerificationFailed() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "Question figure verification failed", null));
  }

  /** 导入任务不存在：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.ImportJobNotFound.class)
  ResponseEntity<Map<String, Object>> assetImportJobNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Import job not found", null));
  }

  /** 非管理员且不是该批次创建者：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.ImportCropDenied.class)
  ResponseEntity<Map<String, Object>> importCropDenied() {
    return ResponseEntity.status(HttpStatus.FORBIDDEN)
        .body(ErrorResponses.body("PERMISSION_DENIED", "无权访问该导入任务的裁剪", null));
  }

  /** 任务还没有裁剪清单：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.RegionsUnavailable.class)
  ResponseEntity<Map<String, Object>> regionsUnavailable() {
    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
        .body(ErrorResponses.body("VALIDATION_ERROR", "任务还没有裁剪清单", null));
  }

  /** 材料摘要与当前版本不一致：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.MaterialHashMismatch.class)
  ResponseEntity<Map<String, Object>> materialHashMismatch() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "材料摘要与当前版本不一致", null));
  }

  /** 材料修订已过期：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.MaterialRevisionStale.class)
  ResponseEntity<Map<String, Object>> materialRevisionStale() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "材料修订已过期", null));
  }

  /** 裁剪预览已过期：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.CropPreviewStale.class)
  ResponseEntity<Map<String, Object>> cropPreviewStale() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "裁剪预览已过期", null));
  }

  /** 裁剪预览与材料摘要不一致：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.PreviewHashMismatch.class)
  ResponseEntity<Map<String, Object>> previewHashMismatch() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "裁剪预览与材料摘要不一致", null));
  }

  /** 题目裁剪不存在：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.CropNotFound.class)
  ResponseEntity<Map<String, Object>> cropNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "题目裁剪不存在", null));
  }

  /** 裁剪片段不存在：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.CropPartMissing.class)
  ResponseEntity<Map<String, Object>> cropPartMissing() {
    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
        .body(ErrorResponses.body("VALIDATION_ERROR", "裁剪片段不存在", null));
  }

  /** 候选来源材料包冲突：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.CandidateBundleConflict.class)
  ResponseEntity<Map<String, Object>> candidateBundleConflict() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT", "Question candidate source bundle conflict", null));
  }

  /** 片段编号非法：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.SourcePartInvalid.class)
  ResponseEntity<Map<String, Object>> sourcePartInvalid() {
    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
        .body(ErrorResponses.body("VALIDATION_ERROR", "Source part is invalid", null));
  }

  /** 无哈希且取不到当前确认版本：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.ConfirmedBundleUnavailable.class)
  ResponseEntity<Map<String, Object>> confirmedBundleUnavailable() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "材料不是当前确认版本", null));
  }

  /** 配图不存在：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.FigureNotFound.class)
  ResponseEntity<Map<String, Object>> figureNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "配图不存在", null));
  }

  /** 题目片段不存在：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.PartNotFound.class)
  ResponseEntity<Map<String, Object>> partNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "题目片段不存在", null));
  }

  /** 材料产物不存在（缺行、类型或 MIME 不符）：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.MaterialArtifactMissing.class)
  ResponseEntity<Map<String, Object>> materialArtifactMissing() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "材料产物不存在", null));
  }

  /** 材料产物摘要或大小不符：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.MaterialArtifactChanged.class)
  ResponseEntity<Map<String, Object>> materialArtifactChanged() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "材料产物校验失败", null));
  }

  /** 候选来源证据不可用（候选不可审、未关联或类型不符）：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.CandidateEvidenceNotFound.class)
  ResponseEntity<Map<String, Object>> candidateEvidenceNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(
            ErrorResponses.body("RESOURCE_NOT_FOUND", "Candidate source evidence not found", null));
  }

  /** 候选来源证据的字节与记录不符：与 Python 同码同消息。 */
  @ExceptionHandler(AssetAccessService.CandidateEvidenceVerificationFailed.class)
  ResponseEntity<Map<String, Object>> candidateEvidenceVerificationFailed() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "Source evidence verification failed", null));
  }

  /** 试卷删除失败：与 Python 同码同消息（批删里被逐项捕获，历史结果删除会抛到这里）。 */
  @ExceptionHandler(PaperDeletionService.DeletionFailure.class)
  ResponseEntity<Map<String, Object>> paperDeletionFailure(
      PaperDeletionService.DeletionFailure ex) {
    HttpStatus status =
        "RESOURCE_IN_USE".equals(ex.code()) ? HttpStatus.CONFLICT : HttpStatus.CONFLICT;
    return ResponseEntity.status(status)
        .body(ErrorResponses.body(ex.code(), ex.getMessage(), null));
  }

  /** 非管理员执行删除：与 Python {@code _require_admin} 同码同消息。 */
  @ExceptionHandler(PaperDeletionService.AdminRequired.class)
  ResponseEntity<Map<String, Object>> paperDeletionAdminRequired() {
    return ResponseEntity.status(HttpStatus.FORBIDDEN)
        .body(ErrorResponses.body("PERMISSION_DENIED", "Administrator permission required", null));
  }

  /** 试卷版本冲突：与 Python assert_version 的码与消息一致。 */
  @ExceptionHandler(PaperEditService.PaperVersionConflict.class)
  ResponseEntity<Map<String, Object>> paperVersionConflict() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "Paper version conflict", null));
  }

  /** 试卷编辑请求体校验失败：沿用 FastAPI/Pydantic 的 422 detail 形状。 */
  @ExceptionHandler(PaperEditService.PaperValidation.class)
  ResponseEntity<Map<String, Object>> paperValidation(PaperEditService.PaperValidation ex) {
    var validation =
        new RequestValidation(ex.type(), "body", ex.field(), ex.message(), ex.input(), null);
    return ResponseEntity.unprocessableEntity()
        .body(Map.<String, Object>of("detail", validation.detail()));
  }

  /**
   * 用量查询参数校验失败：沿用 FastAPI/Pydantic 的 422 detail 形状。
   *
   * <p>这些参数在 Python 侧由 {@code Query(ge=...)} 与 {@code Literal[...]} 在进入业务函数前拦下，
   * 前端拿到的就是这一条明细，因此不能降级成 400。
   */
  @ExceptionHandler(ModelUsageService.InvalidUsageQuery.class)
  ResponseEntity<Map<String, Object>> usageQuery(ModelUsageService.InvalidUsageQuery ex) {
    var validation =
        new RequestValidation(ex.type(), "query", ex.field(), ex.message(), ex.input(), null);
    return ResponseEntity.unprocessableEntity()
        .body(Map.<String, Object>of("detail", validation.detail()));
  }

  /** 题目读入口的 404：与 Python question_or_404 的消息逐字一致。 */
  @ExceptionHandler(QuestionQueryService.QuestionNotFound.class)
  ResponseEntity<Map<String, Object>> questionNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Question not found", null));
  }

  /** 题目版本冲突：与 Python assert_version 的码与消息一致。 */
  @ExceptionHandler(QuestionEditService.QuestionVersionConflict.class)
  ResponseEntity<Map<String, Object>> questionVersionConflict() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "Question version conflict", null));
  }

  /** 题目编辑请求体校验失败：沿用 FastAPI/Pydantic 的 422 detail 形状。 */
  @ExceptionHandler(QuestionEditService.QuestionValidation.class)
  ResponseEntity<Map<String, Object>> questionValidation(
      QuestionEditService.QuestionValidation ex) {
    var validation =
        new RequestValidation(ex.type(), "body", ex.field(), ex.message(), ex.input(), null);
    return ResponseEntity.unprocessableEntity()
        .body(Map.<String, Object>of("detail", validation.detail()));
  }

  /** 请求体里的配图项校验失败：loc 带数组下标，与 Pydantic 的嵌套定位一致。 */
  @ExceptionHandler(QuestionFigures.Invalid.class)
  ResponseEntity<Map<String, Object>> figureValidation(QuestionFigures.Invalid ex) {
    var validation =
        new RequestValidation(ex.type(), ex.location(), ex.message(), ex.input(), null);
    return ResponseEntity.unprocessableEntity()
        .body(Map.<String, Object>of("detail", validation.detail()));
  }

  /** 业务校验失败：与 Python BusinessError(VALIDATION_ERROR) 一致，状态码 400。 */
  @ExceptionHandler(QuestionEditService.BusinessValidation.class)
  ResponseEntity<Map<String, Object>> businessValidation(
      QuestionEditService.BusinessValidation ex) {
    return ResponseEntity.badRequest()
        .body(ErrorResponses.body("VALIDATION_ERROR", ex.getMessage(), null));
  }

  /** 题目向量用途控制行缺失：与 Python CONFIG_UNAVAILABLE 同码同消息。 */
  @ExceptionHandler(QuestionEditService.ConfigUnavailable.class)
  ResponseEntity<Map<String, Object>> configUnavailable() {
    return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
        .body(ErrorResponses.body("CONFIG_UNAVAILABLE", "Model purpose control is missing", null));
  }

  /** 候选版本冲突：与 Python assert_version 的码与消息一致。 */
  @ExceptionHandler(CandidateReviewService.CandidateVersionConflict.class)
  ResponseEntity<Map<String, Object>> candidateVersionConflict() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "Question candidate version conflict", null));
  }

  /** 非管理员删除正式题：与 Python require_admin 同码同消息。 */
  @ExceptionHandler(QuestionDeletionService.AdminRequired.class)
  ResponseEntity<Map<String, Object>> questionDeleteAdminRequired() {
    return ResponseEntity.status(HttpStatus.FORBIDDEN)
        .body(ErrorResponses.body("PERMISSION_DENIED", "Administrator permission required", null));
  }

  /** 非管理员执行批量删除：与 Python require_admin 同码同消息。 */
  @ExceptionHandler(BatchReviewService.QuestionValidation403.class)
  ResponseEntity<Map<String, Object>> batchAdminRequired(
      BatchReviewService.QuestionValidation403 ex) {
    return ResponseEntity.status(HttpStatus.FORBIDDEN)
        .body(ErrorResponses.body("PERMISSION_DENIED", ex.getMessage(), null));
  }

  /** 同一试卷来源序号已被别的候选占用。 */
  @ExceptionHandler(CandidateReviewService.DuplicatePublish.class)
  ResponseEntity<Map<String, Object>> duplicatePublish() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "DUPLICATE_PUBLISH", "Paper question source order is already linked", null));
  }

  /** 已关联正式题的版本与请求不一致：与 Python 同码同消息。 */
  @ExceptionHandler(CandidateReviewService.FormalQuestionVersionConflict.class)
  ResponseEntity<Map<String, Object>> formalQuestionVersionConflict() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", "Formal question version conflict", null));
  }

  /** 重复关联的目标正式题不存在。 */
  @ExceptionHandler(CandidateReviewService.QuestionNotFound.class)
  ResponseEntity<Map<String, Object>> linkedQuestionNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Question not found", null));
  }

  @ExceptionHandler(ProcessPolicyService.InvalidRequest.class)
  ResponseEntity<Map<String, Object>> processPolicyRequestInvalid(
      ProcessPolicyService.InvalidRequest ex) {
    var validation =
        new RequestValidation(ex.type(), "body", ex.field(), ex.getMessage(), null, null);
    return ResponseEntity.unprocessableEntity().body(Map.of("detail", validation.detail()));
  }

  @ExceptionHandler(ProcessPolicyService.InvalidParameters.class)
  ResponseEntity<Map<String, Object>> processPolicyInvalid() {
    return ResponseEntity.unprocessableEntity()
        .body(ErrorResponses.body("VALIDATION_ERROR", "存在未知字段、只读执行约束冲突或流程参数超出允许范围", null));
  }

  @ExceptionHandler(ProcessPolicyService.VersionConflict.class)
  ResponseEntity<Map<String, Object>> processPolicyVersionConflict(
      ProcessPolicyService.VersionConflict ex) {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT",
                "流程设置版本已变化，请刷新后重试",
                Map.of("current_version", ex.currentVersion())));
  }

  @ExceptionHandler(ProcessPolicyService.PurposeNotSupported.class)
  ResponseEntity<Map<String, Object>> processPolicyUnsupported() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "流程用途不受支持", null));
  }

  @ExceptionHandler(ProcessPolicyService.Unavailable.class)
  ResponseEntity<Map<String, Object>> processPolicyUnavailable(
      ProcessPolicyService.Unavailable ex) {
    return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
        .body(ErrorResponses.body("CONFIG_UNAVAILABLE", ex.getMessage(), null));
  }

  /** 审核策略请求体校验失败：沿用 FastAPI/Pydantic 的 422 detail 形状。 */
  @ExceptionHandler(ReviewPolicyService.ReviewPolicyValidation.class)
  ResponseEntity<Map<String, Object>> reviewPolicyValidation(
      ReviewPolicyService.ReviewPolicyValidation ex) {
    var validation =
        ex.field() == null
            ? new RequestValidation(ex.type(), List.of("body"), ex.message(), ex.input(), null)
            : new RequestValidation(ex.type(), "body", ex.field(), ex.message(), ex.input(), null);
    return ResponseEntity.unprocessableEntity()
        .body(Map.<String, Object>of("detail", validation.detail()));
  }

  /** 审核策略版本冲突：与 Python 同码同消息，并带上 details.current_version。 */
  @ExceptionHandler(ReviewPolicyService.ReviewPolicyVersionConflict.class)
  ResponseEntity<Map<String, Object>> reviewPolicyVersionConflict(
      ReviewPolicyService.ReviewPolicyVersionConflict ex) {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT",
                "Review policy version conflict",
                Map.of("current_version", ex.currentVersion())));
  }

  /** 非管理员访问管理员入口：与 Python require_admin 同码同消息。 */
  @ExceptionHandler(ReviewPolicyService.AdminRequired.class)
  ResponseEntity<Map<String, Object>> adminRequired() {
    return ResponseEntity.status(HttpStatus.FORBIDDEN)
        .body(ErrorResponses.body("PERMISSION_DENIED", "Administrator permission required", null));
  }

  /** 非管理员访问模型提供方入口：与 Python require_admin 同码同消息。 */
  @ExceptionHandler(ModelProviderService.AdminRequired.class)
  ResponseEntity<Map<String, Object>> modelProviderAdminRequired() {
    return ResponseEntity.status(HttpStatus.FORBIDDEN)
        .body(ErrorResponses.body("PERMISSION_DENIED", "Administrator permission required", null));
  }

  /** 非管理员访问模型提供方写入口：与 Python require_admin 同码同消息。 */
  @ExceptionHandler(ModelProviderWriteService.AdminRequired.class)
  ResponseEntity<Map<String, Object>> modelProviderWriteAdminRequired() {
    return ResponseEntity.status(HttpStatus.FORBIDDEN)
        .body(ErrorResponses.body("PERMISSION_DENIED", "Administrator permission required", null));
  }

  /** 非管理员访问绑定启停入口。 */
  @ExceptionHandler(ModelBindingWriteService.AdminRequired.class)
  ResponseEntity<Map<String, Object>> modelBindingWriteAdminRequired() {
    return ResponseEntity.status(HttpStatus.FORBIDDEN)
        .body(ErrorResponses.body("PERMISSION_DENIED", "Administrator permission required", null));
  }

  /** 绑定状态不允许删除：details 带当前状态。 */
  @ExceptionHandler(ModelBindingWriteService.BindingNotDeletable.class)
  ResponseEntity<Map<String, Object>> modelBindingNotDeletable(
      ModelBindingWriteService.BindingNotDeletable ex) {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT",
                "Only unused, active or retired model bindings can be deleted",
                Map.of("current_status", ex.currentStatus())));
  }

  /** 绑定仍被其它数据引用：与 Python 的 RESOURCE_IN_USE 同码。 */
  @ExceptionHandler(ModelBindingWriteService.ResourceInUse.class)
  ResponseEntity<Map<String, Object>> modelBindingInUse(ModelBindingWriteService.ResourceInUse ex) {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("RESOURCE_IN_USE", ex.getMessage(), ex.details()));
  }

  /** 草稿请求体校验失败：沿用 FastAPI 的 422 detail 形状。 */
  @ExceptionHandler(ModelBindingWriteService.DraftValidation.class)
  ResponseEntity<Map<String, Object>> modelBindingDraftInvalid(
      ModelBindingWriteService.DraftValidation ex) {
    return ResponseEntity.status(HttpStatus.UNPROCESSABLE_ENTITY)
        .body(Map.of("detail", ex.detail()));
  }

  /** 该用途不支持对话补全草稿：与 Python 同码同消息。 */
  @ExceptionHandler(ModelBindingWriteService.PurposeNotSupported.class)
  ResponseEntity<Map<String, Object>> modelBindingPurposeUnsupported() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(
            ErrorResponses.body(
                "RESOURCE_NOT_FOUND", "Model binding purpose is not supported", null));
  }

  /** 提供方未启用。 */
  @ExceptionHandler(ModelBindingWriteService.ProviderNotEnabled.class)
  ResponseEntity<Map<String, Object>> modelBindingProviderDisabled() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT",
                "Model provider must be enabled before creating a binding draft",
                null));
  }

  /** 提供方当前版本没有 revision。 */
  @ExceptionHandler(ModelBindingWriteService.ProviderRevisionMissing.class)
  ResponseEntity<Map<String, Object>> modelBindingRevisionMissing() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT",
                "Model provider has no revision for the current version",
                null));
  }

  /** 模型未配置或能力不符：消息由异常带出，与 Python 同码。 */
  @ExceptionHandler(ModelBindingWriteService.ModelNotConfigured.class)
  ResponseEntity<Map<String, Object>> modelBindingModelNotConfigured(
      ModelBindingWriteService.ModelNotConfigured ex) {
    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
        .body(ErrorResponses.body("VALIDATION_ERROR", ex.getMessage(), null));
  }

  /** 绑定不存在。 */
  @ExceptionHandler(ModelBindingWriteService.BindingNotFound.class)
  ResponseEntity<Map<String, Object>> modelBindingNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Model binding not found", null));
  }

  /** 绑定版本不符：details 带当前版本。 */
  @ExceptionHandler(ModelBindingWriteService.BindingVersionConflict.class)
  ResponseEntity<Map<String, Object>> modelBindingVersionConflict(
      ModelBindingWriteService.BindingVersionConflict ex) {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT",
                "Model binding version conflict",
                Map.of("current_version", ex.currentVersion())));
  }

  /** 只有生效中的配置能停用或恢复：details 带当前状态。 */
  @ExceptionHandler(ModelBindingWriteService.BindingNotActive.class)
  ResponseEntity<Map<String, Object>> modelBindingNotActive(
      ModelBindingWriteService.BindingNotActive ex) {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT",
                "Only the active model binding can be paused or resumed",
                Map.of("current_status", ex.currentStatus())));
  }

  /** 启用入口拿到的不是对话补全用途：details 带真实用途，与 Python 同码同消息。 */
  @ExceptionHandler(ModelBindingWriteService.BindingPurposeMismatch.class)
  ResponseEntity<Map<String, Object>> modelBindingPurposeMismatch(
      ModelBindingWriteService.BindingPurposeMismatch ex) {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT",
                "Model binding purpose mismatch",
                Map.of("purpose", ex.purpose())));
  }

  /** 只有 ready 的配置能启用：details 带当前状态，与 Python 同码同消息。 */
  @ExceptionHandler(ModelBindingWriteService.BindingNotReady.class)
  ResponseEntity<Map<String, Object>> modelBindingNotReady(
      ModelBindingWriteService.BindingNotReady ex) {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT",
                "Model binding is not ready",
                Map.of("current_status", ex.currentStatus())));
  }

  /**
   * 向量用途的启用尚未迁移：回 501 而不是假装成功。
   *
   * <p>这条路由的对话分支已交付，但向量分支要先建向量重建任务，属范围外未完成工作。 用一个明确的 501 让调用方知道「这条能力还不在这里」，好过静默走错分支。
   */
  @ExceptionHandler(ModelBindingWriteService.EmbeddingActivationNotImplemented.class)
  ResponseEntity<Map<String, Object>> modelBindingEmbeddingActivationUnsupported() {
    return ResponseEntity.status(HttpStatus.NOT_IMPLEMENTED)
        .body(
            ErrorResponses.body(
                "NOT_IMPLEMENTED",
                "Embedding model activation is not implemented in this slice",
                null));
  }

  /** 新建/更新请求体校验失败：沿用 FastAPI 的 422 detail 形状。 */
  @ExceptionHandler(ProviderCreateInput.Invalid.class)
  ResponseEntity<Map<String, Object>> providerInputInvalid(ProviderCreateInput.Invalid ex) {
    return ResponseEntity.status(HttpStatus.UNPROCESSABLE_ENTITY)
        .body(Map.of("detail", ex.detail()));
  }

  /**
   * 换钥探测失败：与 Python 的 BINDING_FAILED 同码，details 说明这次验了哪种能力。
   *
   * <p>消息明确写出「changes were not applied」—— 调用方必须知道配置**没有被改**。
   */
  @ExceptionHandler(ModelProviderWriteService.ConnectionTestFailed.class)
  ResponseEntity<Map<String, Object>> providerConnectionTestFailed(
      ModelProviderWriteService.ConnectionTestFailed ex) {
    ModelProviderTestDto test = ex.test();
    Map<String, Object> details = new LinkedHashMap<>();
    details.put("status", test.status());
    details.put("version", test.version());
    details.put("tested_at", test.testedAt());
    details.put("probe_kind", test.probeKind());
    details.put("purpose", test.purpose());
    details.put("model_name", test.modelName());
    details.put("failure_reason", test.failureReason());
    return ResponseEntity.status(HttpStatus.UNPROCESSABLE_ENTITY)
        .body(
            ErrorResponses.body(
                "BINDING_FAILED",
                "Model provider connection test failed; changes were not applied",
                details));
  }

  /** 改价目标不存在：与 Python 同码同消息。 */
  @ExceptionHandler(ModelPriceService.PriceTargetNotFound.class)
  ResponseEntity<Map<String, Object>> modelPriceTargetNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Model price target not found", null));
  }

  /** 两个价格必须同空同非空：与 Python 的 VALIDATION_ERROR 同码同消息。 */
  @ExceptionHandler(ModelPriceService.PricesMustBePaired.class)
  ResponseEntity<Map<String, Object>> modelPricesMustBePaired() {
    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
        .body(
            ErrorResponses.body(
                "VALIDATION_ERROR", "Input and output prices must be set together", null));
  }

  /** 更新请求语义不合法。 */
  @ExceptionHandler(ModelProviderWriteService.UpdateRejected.class)
  ResponseEntity<Map<String, Object>> providerUpdateRejected(
      ModelProviderWriteService.UpdateRejected ex) {
    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
        .body(ErrorResponses.body("VALIDATION_ERROR", ex.getMessage(), null));
  }

  /** 出站地址被 SSRF 守卫拒绝：与 Python 的 VALIDATION_ERROR 同码同消息。 */
  @ExceptionHandler(ProviderTargets.Rejected.class)
  ResponseEntity<Map<String, Object>> providerTargetRejected() {
    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
        .body(
            ErrorResponses.body("VALIDATION_ERROR", "Model provider target is not allowed", null));
  }

  /** 提供方名称或模型 id 已被占用。 */
  @ExceptionHandler(ModelProviderWriteService.ProviderNameConflict.class)
  ResponseEntity<Map<String, Object>> providerNameConflict() {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT", "Model provider name or model id already exists", null));
  }

  /** 模型提供方不存在：与 Python 的 RESOURCE_NOT_FOUND 同码同消息。 */
  @ExceptionHandler(ModelProviderWriteService.ProviderNotFound.class)
  ResponseEntity<Map<String, Object>> modelProviderNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Model provider not found", null));
  }

  /** 模型提供方版本不符：details 带当前版本，与 Python 同形。 */
  @ExceptionHandler(ModelProviderWriteService.ProviderVersionConflict.class)
  ResponseEntity<Map<String, Object>> modelProviderVersionConflict(
      ModelProviderWriteService.ProviderVersionConflict ex) {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(
            ErrorResponses.body(
                "VERSION_CONFLICT",
                "Model provider version conflict",
                Map.of("current_version", ex.currentVersion())));
  }

  /** 删除被业务状态挡住：消息由异常带出，只有「仍被绑定引用」才带 details。 */
  @ExceptionHandler(ModelProviderWriteService.ProviderDeleteBlocked.class)
  ResponseEntity<Map<String, Object>> modelProviderDeleteBlocked(
      ModelProviderWriteService.ProviderDeleteBlocked ex) {
    return ResponseEntity.status(HttpStatus.CONFLICT)
        .body(ErrorResponses.body("VERSION_CONFLICT", ex.getMessage(), ex.details()));
  }

  /** 备用模型语义校验失败：与 Python 的 VALIDATION_ERROR 同码同消息。 */
  @ExceptionHandler(ModelBindingWriteService.FallbackValidationError.class)
  ResponseEntity<Map<String, Object>> fallbackValidationError(
      ModelBindingWriteService.FallbackValidationError ex) {
    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
        .body(ErrorResponses.body("VALIDATION_ERROR", ex.getMessage(), null));
  }

  /** 非管理员访问模型绑定入口：与 Python require_admin 同码同消息。 */
  @ExceptionHandler(ModelBindingService.AdminRequired.class)
  ResponseEntity<Map<String, Object>> modelBindingAdminRequired() {
    return ResponseEntity.status(HttpStatus.FORBIDDEN)
        .body(ErrorResponses.body("PERMISSION_DENIED", "Administrator permission required", null));
  }

  /** 候选不存在：与 Python candidate_or_404 的码与消息一致。 */
  @ExceptionHandler(ReviewQueryService.CandidateNotFound.class)
  ResponseEntity<Map<String, Object>> candidateNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Question candidate not found", null));
  }

  /** 候选引用的任务缺失。 */
  @ExceptionHandler(ReviewQueryService.ImportJobNotFound.class)
  ResponseEntity<Map<String, Object>> importJobNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Import job not found", null));
  }

  /** 可见性通过但上下文行缺失的兜底 404。 */
  @ExceptionHandler(ReviewQueryService.ReviewContextNotFound.class)
  ResponseEntity<Map<String, Object>> reviewContextNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(
            ErrorResponses.body("RESOURCE_NOT_FOUND", "Candidate review context not found", null));
  }

  /** 未发布材料的授权失败：与 Python assert_mineru_actor 同码同消息。 */
  @ExceptionHandler(ReviewQueryService.ReviewPermissionDenied.class)
  ResponseEntity<Map<String, Object>> reviewPermissionDenied() {
    return ResponseEntity.status(HttpStatus.FORBIDDEN)
        .body(ErrorResponses.body("PERMISSION_DENIED", "无权访问该导入任务的未发布材料", null));
  }

  /** 候选不属于可发布结果；消息逐字来自 Python 的抛出点。 */
  @ExceptionHandler(ReviewQueryService.DraftNotPublishable.class)
  ResponseEntity<Map<String, Object>> draftNotPublishable(
      ReviewQueryService.DraftNotPublishable ex) {
    return ResponseEntity.status(HttpStatus.UNPROCESSABLE_ENTITY)
        .body(ErrorResponses.body("DRAFT_NOT_PUBLISHABLE", ex.message(), null));
  }

  /** 没有生效嵌入绑定。 */
  @ExceptionHandler(QuestionQueryService.ModelNotConfigured.class)
  ResponseEntity<Map<String, Object>> modelNotConfigured() {
    return ResponseEntity.status(HttpStatus.UNPROCESSABLE_ENTITY)
        .body(
            ErrorResponses.body(
                "MODEL_NOT_CONFIGURED", "Active embedding binding is unavailable", null));
  }

  /** 生效绑定处于隔离命名空间：503 并带 Python 同样的 details。 */
  @ExceptionHandler(QuestionQueryService.NamespaceQuarantined.class)
  ResponseEntity<Map<String, Object>> namespaceQuarantined() {
    return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE)
        .body(
            ErrorResponses.body(
                "EMBEDDING_NAMESPACE_QUARANTINED",
                "Embedding namespace is quarantined; retry after repair completes",
                Map.of("retryable", false, "reprocess_required", true)));
  }

  /** RPC 已映射好的 HTTP 失败：状态/正文/关联 ID 原样写出，不再二次包装。 */
  @ExceptionHandler(RpcFailure.class)
  ResponseEntity<Map<String, Object>> rpcFailure(RpcFailure ex) {
    return ResponseEntity.status(ex.httpStatus()).body(ex.body());
  }

  /** Bearer 在入口无法成立：与既有 401 形状一致，消息只来自已审定静态文本。 */
  @ExceptionHandler(InvalidTokenException.class)
  ResponseEntity<Map<String, Object>> invalidToken(InvalidTokenException ex) {
    return ResponseEntity.status(HttpStatus.UNAUTHORIZED)
        .body(ErrorResponses.body("INVALID_TOKEN", ex.getMessage(), null));
  }

  // FastAPI 的参数解析错误不是 BusinessError：保持原生 {detail:[...]} 形式。
  @ExceptionHandler(RequestValidation.class)
  ResponseEntity<Map<String, Object>> validation(RequestValidation ex) {
    return ResponseEntity.unprocessableEntity().body(Map.of("detail", ex.detail()));
  }

  /**
   * 未匹配任何路由：FastAPI 对未知路径回 404 与 {@code {"detail": "Not Found"}}。
   *
   * <p>不映射的话会落到下面的兜底处理器变成 500 —— 未知路径在 Python 侧是 404，不是服务器错误。
   */
  @ExceptionHandler(NoResourceFoundException.class)
  ResponseEntity<Map<String, Object>> unmatchedRoute() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND).body(Map.of("detail", "Not Found"));
  }

  /** 兜底处理：任何未单独映射的异常都返回不泄露内部细节的 500。 */
  @ExceptionHandler(Exception.class)
  ResponseEntity<Map<String, Object>> unexpected(Exception ex) {
    // 不在响应或日志中写入异常消息、SQL、连接串或请求头。
    return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
        .body(ErrorResponses.body("INTERNAL_ERROR", "Internal server error", null));
  }
}
