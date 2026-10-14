/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ImportWriteController.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.backend.integration.python.PythonCapabilitiesClient;
import com.mathagent.backend.integration.python.RpcCallContext;
import com.mathagent.backend.integration.python.RpcErrorMapper;
import com.mathagent.backend.integration.python.RpcProjection;
import com.mathagent.contracts.pythoncapabilities.v1.BatchKey;
import com.mathagent.contracts.pythoncapabilities.v1.ItemKey;
import com.mathagent.contracts.pythoncapabilities.v1.JobKey;
import com.mathagent.contracts.pythoncapabilities.v1.ReprocessImportJobRequest;
import com.mathagent.contracts.pythoncapabilities.v1.ZjwBatchView;
import jakarta.servlet.http.HttpServletRequest;
import java.util.Map;
import java.util.UUID;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 组卷网批次的两个写入入口：提交与取消发现。
 *
 * <p>**这两个都是非幂等/写操作**，业务规则（可见性、终态判定、派发失败留痕）全部由 Python 侧 同一份实现决定，Java 只做入口校验与投影，不复制业务规则、不自动重试。 提交请求在
 * Java 侧先按 FastAPI 的字段级形状校验（见 {@link ImportZjwBatchRequest}）， 这样非法输入不会变成一次远程调用。
 */
@RestController
@RequestMapping("/api/v1")
public class ImportWriteController {
  private final PythonCapabilitiesClient client;

  /** 注入 RPC 客户端。 */
  public ImportWriteController(PythonCapabilitiesClient client) {
    this.client = client;
  }

  /** 提交组卷网发现批次；成功后 202，`dispatch_pending` 说明后台派发是否已失败待重试。 */
  @PostMapping("/imports/zjw-batches")
  public ResponseEntity<Map<String, Object>> submitZjwBatch(
      @RequestBody Map<String, Object> body,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    var parsed = ImportZjwBatchRequest.parse(body);
    var context = RpcCallContext.from(authorization, request.getHeader("X-Request-ID"));
    try {
      return ResponseEntity.status(HttpStatus.ACCEPTED)
          .body(RpcProjection.batch(client.submitZjwBatch(context, parsed)));
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 请求取消导入任务；返回取消后的任务详情。 */
  @PostMapping("/imports/{job_id}/cancel")
  public Map<String, Object> cancelImportJob(
      @PathVariable("job_id") String jobId,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    UUID id = UuidParameter.parse(jobId, "job_id");
    var context = RpcCallContext.from(authorization, request.getHeader("X-Request-ID"));
    try {
      return RpcProjection.job(
          client.cancelImportJob(context, JobKey.newBuilder().setJobId(id.toString()).build()));
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 重试失败的导入任务并重新排队；只有失败任务可重试，其余给 409。 */
  @PostMapping("/imports/{job_id}/retry")
  public ResponseEntity<Map<String, Object>> retryImportJob(
      @PathVariable("job_id") String jobId,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    UUID id = UuidParameter.parse(jobId, "job_id");
    var context = RpcCallContext.from(authorization, request.getHeader("X-Request-ID"));
    try {
      return ResponseEntity.status(HttpStatus.ACCEPTED)
          .body(
              RpcProjection.job(
                  client.retryImportJob(
                      context, JobKey.newBuilder().setJobId(id.toString()).build())));
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /**
   * 按指定模式新建重处理子任务；管理员入口，返回新任务的详情（202）。
   *
   * <p>请求体只接受 `mode` 与三个可选引用；缺 `mode` 或类型不对按 422 拒绝，不落到 RPC。
   */
  @PostMapping("/imports/{job_id}/reprocess")
  public ResponseEntity<Map<String, Object>> reprocessImportJob(
      @PathVariable("job_id") String jobId,
      @RequestBody Map<String, Object> body,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    UUID id = UuidParameter.parse(jobId, "job_id");
    ReprocessImportJobRequest.Builder builder =
        ReprocessImportJobRequest.newBuilder().setJobId(id.toString());
    Object mode = body.get("mode");
    if (!(mode instanceof String text) || text.isBlank()) {
      throw new RequestValidation(
          mode == null ? "missing" : "string_type",
          "body",
          "mode",
          mode == null ? "Field required" : "Input should be a valid string",
          mode,
          null);
    }
    builder.setMode(text);
    if (body.containsKey("configuration_mode")) {
      Object configuration = body.get("configuration_mode");
      if (!(configuration instanceof String value)
          || !(value.equals("inherit") || value.equals("current"))) {
        throw new RequestValidation(
            "literal_error",
            "body",
            "configuration_mode",
            "Input should be 'inherit' or 'current'",
            configuration,
            null);
      }
      builder.setConfigurationMode(value);
    }
    optionalUuid(body, "source_job_id", builder::setSourceJobId);
    optionalUuid(body, "markdown_artifact_id", builder::setMarkdownArtifactId);
    Object pipeline = body.get("pipeline_version");
    if (pipeline != null) {
      if (!(pipeline instanceof String value)) {
        throw new RequestValidation(
            "string_type",
            "body",
            "pipeline_version",
            "Input should be a valid string",
            pipeline,
            null);
      }
      builder.setPipelineVersion(value);
    }
    var context = RpcCallContext.from(authorization, request.getHeader("X-Request-ID"));
    try {
      return ResponseEntity.status(HttpStatus.ACCEPTED)
          .body(RpcProjection.job(client.reprocessImportJob(context, builder.build())));
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 可选 UUID 字段：给了就按 UUID 解析，非法即 422。 */
  private static void optionalUuid(
      Map<String, Object> body, String name, java.util.function.Consumer<String> setter) {
    Object raw = body.get(name);
    if (raw == null) return;
    if (!(raw instanceof String text)) {
      throw new RequestValidation(
          "string_type", "body", name, "Input should be a valid string", raw, null);
    }
    setter.accept(UuidParameter.parse(text, name).toString());
  }

  /** 管理员删除整条导入记录及其子任务与关联文件，返回分类计数。 */
  @DeleteMapping("/imports/{job_id}")
  public Map<String, Object> deleteImportJob(
      @PathVariable("job_id") String jobId,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    UUID id = UuidParameter.parse(jobId, "job_id");
    var context = RpcCallContext.from(authorization, request.getHeader("X-Request-ID"));
    try {
      return RpcProjection.deletionSummary(
          client.deleteImportJob(context, JobKey.newBuilder().setJobId(id.toString()).build()));
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 请求取消批次发现；创建者或管理员可调用，已终态给 409。 */
  @PostMapping("/imports/batches/{batch_id}/cancel-discovery")
  public Map<String, Object> cancelDiscovery(
      @PathVariable("batch_id") String batchId,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    UUID id = UuidParameter.parse(batchId, "batch_id");
    var context = RpcCallContext.from(authorization, request.getHeader("X-Request-ID"));
    try {
      return RpcProjection.batch(
          client.cancelImportDiscovery(
              context, BatchKey.newBuilder().setBatchId(id.toString()).build()));
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 开始批次执行；创建者或管理员可调用，清单未就绪或终态给 409。成功返回 202。 */
  @PostMapping("/imports/batches/{batch_id}/start")
  public ResponseEntity<Map<String, Object>> startImportBatch(
      @PathVariable("batch_id") String batchId,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    return batchExecution(batchId, request, authorization, "start");
  }

  /** 继续暂停中的批次执行；非暂停态给 409。成功返回 202。 */
  @PostMapping("/imports/batches/{batch_id}/resume")
  public ResponseEntity<Map<String, Object>> resumeImportBatch(
      @PathVariable("batch_id") String batchId,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    return batchExecution(batchId, request, authorization, "resume");
  }

  /** 取消批次执行（非取消发现）；已完成的批次给 409。成功返回 200。 */
  @PostMapping("/imports/batches/{batch_id}/cancel-execution")
  public Map<String, Object> cancelImportBatchExecution(
      @PathVariable("batch_id") String batchId,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    return batchExecution(batchId, request, authorization, "cancel").getBody();
  }

  /** 重试失败批次项；非 failed 项给 422。成功返回 202。 */
  @PostMapping("/imports/batch-items/{item_id}/retry")
  public ResponseEntity<Map<String, Object>> retryImportBatchItem(
      @PathVariable("item_id") String itemId,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    UUID id = UuidParameter.parse(itemId, "item_id");
    var context = RpcCallContext.from(authorization, request.getHeader("X-Request-ID"));
    try {
      Map<String, Object> body =
          RpcProjection.batch(
              client.retryImportBatchItem(
                  context, ItemKey.newBuilder().setItemId(id.toString()).build()));
      return ResponseEntity.status(HttpStatus.ACCEPTED).body(body);
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 三条批次执行控制的共用实现：start/resume 返回 202，cancel 返回 200。 */
  private ResponseEntity<Map<String, Object>> batchExecution(
      String batchId, HttpServletRequest request, String authorization, String action) {
    UUID id = UuidParameter.parse(batchId, "batch_id");
    var context = RpcCallContext.from(authorization, request.getHeader("X-Request-ID"));
    try {
      BatchKey key = BatchKey.newBuilder().setBatchId(id.toString()).build();
      ZjwBatchView view =
          switch (action) {
            case "start" -> client.startImportBatch(context, key);
            case "resume" -> client.resumeImportBatch(context, key);
            default -> client.cancelImportBatchExecution(context, key);
          };
      HttpStatus status = action.equals("cancel") ? HttpStatus.OK : HttpStatus.ACCEPTED;
      return ResponseEntity.status(status).body(RpcProjection.batch(view));
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }
}
