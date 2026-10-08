/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ImportReadController.java）。
 */
package com.mathagent.backend.api;

import com.mathagent.backend.integration.python.PythonCapabilitiesClient;
import com.mathagent.backend.integration.python.RpcCallContext;
import com.mathagent.backend.integration.python.RpcErrorMapper;
import com.mathagent.backend.integration.python.RpcProjection;
import com.mathagent.contracts.pythoncapabilities.v1.BatchKey;
import com.mathagent.contracts.pythoncapabilities.v1.GetRecognitionOptionsRequest;
import com.mathagent.contracts.pythoncapabilities.v1.JobKey;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportBatchesRequest;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportJobsRequest;
import com.mathagent.contracts.pythoncapabilities.v1.PagePreview;
import com.mathagent.contracts.pythoncapabilities.v1.PagePreviewRequest;
import jakarta.servlet.http.HttpServletRequest;
import java.math.BigInteger;
import java.util.Map;
import java.util.UUID;
import java.util.function.Consumer;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * 两个只读 R 的 Java HTTP 入口：只注册 GET /imports 与 GET /imports/{job_id}。
 *
 * <p>没有写入、重试、取消、上传或通用转发入口；业务结果与错误都由 Python 侧查询与错误详情决定。
 */
@RestController
@RequestMapping("/api/v1")
public class ImportReadController {
  // RPC 的 page 是 int32，因此上限取 int 最大值。
  private static final long RPC_PAGE_MAX = Integer.MAX_VALUE;
  private final PythonCapabilitiesClient client;

  /** 注入只读 RPC 客户端。 */
  public ImportReadController(PythonCapabilitiesClient client) {
    this.client = client;
  }

  /** 导入任务列表：分页与可选筛选经 RPC 转发给 Python，业务结果原样投影。 */
  @GetMapping("/imports")
  public Map<String, Object> list(
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    String rawPage = QueryParameters.last(request, "page");
    int page = rpcPage(rawPage, QueryParameters.page(rawPage));
    int pageSize =
        QueryParameters.size("page_size", QueryParameters.last(request, "page_size"), 20, 100);
    ListImportJobsRequest.Builder builder =
        ListImportJobsRequest.newBuilder().setPage(page).setPageSize(pageSize);
    optional(request, "status", builder::setStatus);
    optional(request, "source", builder::setSource);
    optional(request, "title", builder::setTitle);
    var context = context(request, authorization);
    try {
      return RpcProjection.list(client.listImportJobs(context, builder.build()), page, pageSize);
    } catch (IllegalArgumentException error) {
      // 不完整/超限/非有限响应属于协议错误，不能退化成 500。
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  @GetMapping("/imports/{job_id}")
  public Map<String, Object> detail(
      @PathVariable("job_id") String jobId,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    UUID id = UuidParameter.parse(jobId, "job_id");
    var context = context(request, authorization);
    try {
      return RpcProjection.job(
          client.getImportJob(context, JobKey.newBuilder().setJobId(id.toString()).build()));
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /**
   * 按页号返回原页预览 PNG。
   *
   * <p>渲染由 Python 侧的 PyMuPDF 完成，Java 没有 PDF 渲染能力，因此这里只是转发字节。 `source_sha256` 给了就必须是 64 位十六进制，且与当前标准
   * PDF 一致，否则 409。
   */
  @GetMapping("/imports/{job_id}/pages/{page_no}/preview")
  public ResponseEntity<byte[]> pagePreview(
      @PathVariable("job_id") String jobId,
      @PathVariable("page_no") String pageNo,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    UUID id = UuidParameter.parse(jobId, "job_id");
    PagePreviewRequest.Builder builder =
        PagePreviewRequest.newBuilder()
            .setJobId(id.toString())
            .setPageNo(QueryParameters.integer("page_no", pageNo));
    String digest = QueryParameters.last(request, "source_sha256");
    if (digest != null) {
      if (digest.length() != 64) {
        throw new RequestValidation(
            "string_too_short",
            "query",
            "source_sha256",
            "String should have at least 64 characters",
            digest,
            Map.of("min_length", 64));
      }
      builder.setSourceSha256(digest);
    }
    var context = context(request, authorization);
    try {
      PagePreview preview = client.getImportPagePreview(context, builder.build());
      return ResponseEntity.ok()
          .header("Content-Type", preview.getMediaType())
          .body(preview.getContent().toByteArray());
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 逐题识别选项：可用性判定在 Python 侧，这里只投影。 */
  @GetMapping("/imports/recognition-options")
  public Map<String, Object> recognitionOptions(
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    var context = context(request, authorization);
    try {
      return RpcProjection.recognitionOptions(
          client.getRecognitionOptions(context, GetRecognitionOptionsRequest.getDefaultInstance()));
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 组卷网发现批次状态：创建者或管理员可见，其余一律 404。 */
  @GetMapping("/imports/batches/{batch_id}")
  public Map<String, Object> batch(
      @PathVariable("batch_id") String batchId,
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    UUID id = UuidParameter.parse(batchId, "batch_id");
    var context = context(request, authorization);
    try {
      return RpcProjection.batch(
          client.getImportBatch(context, BatchKey.newBuilder().setBatchId(id.toString()).build()));
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 组卷网批次列表：分页 1/20、size<=100，非管理员只看自己创建的批次。 */
  @GetMapping("/imports/batches")
  public Map<String, Object> batches(
      HttpServletRequest request,
      @RequestHeader(name = "Authorization", required = false) String authorization) {
    String rawPage = QueryParameters.last(request, "page");
    int page = rpcPage(rawPage, QueryParameters.page(rawPage));
    int pageSize =
        QueryParameters.size("page_size", QueryParameters.last(request, "page_size"), 20, 100);
    ListImportBatchesRequest.Builder builder =
        ListImportBatchesRequest.newBuilder().setPage(page).setPageSize(pageSize);
    var context = context(request, authorization);
    try {
      return RpcProjection.batchList(
          client.listImportBatches(context, builder.build()), page, pageSize);
    } catch (IllegalArgumentException error) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  private static RpcCallContext context(HttpServletRequest request, String authorization) {
    // 关联 ID 由入口拥有：合法的 X-Request-ID 头优先，否则入口生成；Query 参数不可信。
    return RpcCallContext.from(authorization, request.getHeader("X-Request-ID"));
  }

  /** 查询参数存在时才写入 Protobuf 请求，以保留“未设置”与“空串”的区别。 */
  private static void optional(HttpServletRequest request, String name, Consumer<String> setter) {
    String value = QueryParameters.last(request, name);
    if (value != null) setter.accept(value);
  }

  /** RPC 的 page 是 int32；超出可表示范围时给出 FastAPI 形状的 422，而不是静默截断。 */
  private static int rpcPage(String raw, BigInteger page) {
    if (page.compareTo(BigInteger.valueOf(RPC_PAGE_MAX)) > 0) {
      throw new RequestValidation(
          "less_than_equal",
          "query",
          "page",
          "Input should be less than or equal to " + RPC_PAGE_MAX,
          raw,
          Map.of("le", RPC_PAGE_MAX));
    }
    return page.intValueExact();
  }
}
