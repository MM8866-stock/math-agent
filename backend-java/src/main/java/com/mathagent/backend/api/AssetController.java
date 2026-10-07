/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/AssetController.java）。 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.AssetAccessService;
import com.mathagent.backend.integration.storage.AuthorizedAsset;
import com.mathagent.backend.integration.storage.OpenedAsset;
import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import java.util.UUID;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.servlet.mvc.method.annotation.StreamingResponseBody;

/**
 * 已有资产的授权读取入口，对照 Python {@code app/api/papers.py} 的 {@code FileResponse} 语义。
 *
 * <p>响应头按 Starlette {@code FileResponse} 的实际行为复刻（见 {@link AssetHeaders}）；支持单区间 Range， 与 Python
 * 一致地对不可满足区间回 416、对畸形区间回 400。多区间 multipart 尚未实现。
 */
@RestController
@RequestMapping("/api/v1")
public class AssetController {
  private final AssetAccessService assets;

  /** 注入资产授权服务。 */
  public AssetController(AssetAccessService assets) {
    this.assets = assets;
  }

  /** 试卷标准 PDF：内联返回；文件行缺失或路径越界都按未找到处理。 */
  @GetMapping("/papers/{paper_id}/standard-pdf")
  public ResponseEntity<StreamingResponseBody> paperStandardPdf(
      HttpServletRequest request, @PathVariable("paper_id") String paperId) {
    UUID id = UuidParameter.parse(paperId, "paper_id");
    return file(request, assets.openPaperStandardPdf(id));
  }

  /** 题图：mineru 原图带 inline 文件名，question_figure 分支不带 Content-Disposition。 */
  @GetMapping("/questions/{question_id}/figures/{artifact_id}")
  public ResponseEntity<StreamingResponseBody> questionFigure(
      HttpServletRequest request,
      @PathVariable("question_id") String questionId,
      @PathVariable("artifact_id") String artifactId) {
    UUID question = UuidParameter.parse(questionId, "question_id");
    UUID artifact = UuidParameter.parse(artifactId, "artifact_id");
    return file(request, assets.openQuestionFigure(question, artifact));
  }

  /** 逐题裁剪 PDF：需带包哈希与可选修订号；响应不带 Content-Disposition。 */
  @GetMapping("/imports/{job_id}/bundles/{question_key}/pdf")
  public ResponseEntity<StreamingResponseBody> bundlePdf(
      HttpServletRequest request,
      @PathVariable("job_id") String jobId,
      @PathVariable("question_key") String questionKey,
      @RequestParam(name = "bundle_hash", required = false) String bundleHash,
      @RequestParam(name = "revision", required = false) String revision) {
    UUID job = UuidParameter.parse(jobId, "job_id");
    return file(
        request,
        assets.openBundlePdf(job, questionKey, requiredHash(bundleHash), revisionOf(revision)));
  }

  /** 逐题裁剪图片：按片段 ID 取该片段的预览 PNG；响应不带 Content-Disposition。 */
  @GetMapping("/imports/{job_id}/bundles/{question_key}/images/{part_id}")
  public ResponseEntity<StreamingResponseBody> bundleImage(
      HttpServletRequest request,
      @PathVariable("job_id") String jobId,
      @PathVariable("question_key") String questionKey,
      @PathVariable("part_id") String partId,
      @RequestParam(name = "bundle_hash", required = false) String bundleHash,
      @RequestParam(name = "revision", required = false) String revision) {
    UUID job = UuidParameter.parse(jobId, "job_id");
    return file(
        request,
        assets.openBundleImage(
            job, questionKey, partId, requiredHash(bundleHash), revisionOf(revision)));
  }

  /** 逐题配图：MIME 由字节魔数决定；响应不带 Content-Disposition。 */
  @GetMapping("/imports/{job_id}/bundles/{question_key}/figures/{figure_id}")
  public ResponseEntity<StreamingResponseBody> bundleFigure(
      HttpServletRequest request,
      @PathVariable("job_id") String jobId,
      @PathVariable("question_key") String questionKey,
      @PathVariable("figure_id") String figureId,
      @RequestParam(name = "bundle_hash", required = false) String bundleHash,
      @RequestParam(name = "revision", required = false) String revision) {
    UUID job = UuidParameter.parse(jobId, "job_id");
    return file(
        request,
        assets.openBundleFigure(
            job, questionKey, figureId, requiredHash(bundleHash), revisionOf(revision)));
  }

  /** 已确认来源包的配图：bundle_hash 可省略，省略时取当前确认版本。 */
  @GetMapping("/imports/{job_id}/question-source-bundles/{question_key}/figures/{figure_id}")
  public ResponseEntity<StreamingResponseBody> confirmedBundleFigure(
      HttpServletRequest request,
      @PathVariable("job_id") String jobId,
      @PathVariable("question_key") String questionKey,
      @PathVariable("figure_id") String figureId,
      @RequestParam(name = "bundle_hash", required = false) String bundleHash,
      @RequestParam(name = "revision", required = false) String revision) {
    UUID job = UuidParameter.parse(jobId, "job_id");
    return file(
        request,
        assets.openConfirmedBundleFigure(
            job, questionKey, figureId, optionalHash(bundleHash), revisionOf(revision)));
  }

  /** 可选哈希：缺省或空串都按未提供处理；提供时仍须是 64 字符。 */
  private static String optionalHash(String value) {
    if (value == null || value.isEmpty()) return null;
    return requiredHash(value);
  }

  /** 候选来源材料的逐题 PDF：走候选授权链后返回裁剪 PDF。 */
  @GetMapping("/question-candidates/{candidate_id}/source-materials/pdf")
  public ResponseEntity<StreamingResponseBody> candidateSourcePdf(
      HttpServletRequest request, @PathVariable("candidate_id") String candidateId) {
    return file(
        request,
        assets.openCandidateSourceMaterial(UuidParameter.parse(candidateId, "candidate_id"), null));
  }

  /** 候选来源材料的片段图片：part_id 是 str，不是 UUID。 */
  @GetMapping("/question-candidates/{candidate_id}/source-materials/parts/{part_id}")
  public ResponseEntity<StreamingResponseBody> candidateSourcePart(
      HttpServletRequest request,
      @PathVariable("candidate_id") String candidateId,
      @PathVariable("part_id") String partId) {
    return file(
        request,
        assets.openCandidateSourceMaterial(
            UuidParameter.parse(candidateId, "candidate_id"), partId));
  }

  /** 逐题裁剪预览图：part 默认 0，bundle_hash 可选。 */
  @GetMapping("/imports/{job_id}/regions/{question_key}/preview")
  public ResponseEntity<StreamingResponseBody> questionPreview(
      HttpServletRequest request,
      @PathVariable("job_id") String jobId,
      @PathVariable("question_key") String questionKey,
      @RequestParam(name = "part", required = false) String part,
      @RequestParam(name = "revision", required = false) String revision,
      @RequestParam(name = "bundle_hash", required = false) String bundleHash) {
    UUID job = UuidParameter.parse(jobId, "job_id");
    return file(
        request,
        assets.openQuestionPreview(
            job, questionKey, partOf(part), revisionOf(revision), optionalHash(bundleHash)));
  }

  /** 与 Python {@code Query(0, ge=0)} 一致：缺省为 0，非空时必须是 >=0 的整数。 */
  private static int partOf(String value) {
    if (value == null) return 0;
    int parsed = QueryParameters.integer("part", value);
    if (parsed < 0) {
      throw new RequestValidation(
          "greater_than_equal",
          "query",
          "part",
          "Input should be greater than or equal to 0",
          value,
          Map.of("ge", 0));
    }
    return parsed;
  }

  /** 与 Python {@code Query(min_length=64, max_length=64)} 一致的必填校验。 */
  private static String requiredHash(String value) {
    if (value == null) {
      throw new RequestValidation("missing", "query", "bundle_hash", "Field required", null, null);
    }
    if (value.length() < 64) {
      throw new RequestValidation(
          "string_too_short",
          "query",
          "bundle_hash",
          "String should have at least 64 characters",
          value,
          Map.of("min_length", 64));
    }
    if (value.length() > 64) {
      throw new RequestValidation(
          "string_too_long",
          "query",
          "bundle_hash",
          "String should have at most 64 characters",
          value,
          Map.of("max_length", 64));
    }
    return value;
  }

  /** 与 Python {@code Query(default=None, ge=1)} 一致：缺省为 null，非空时必须是 >=1 的整数。 */
  private static Integer revisionOf(String value) {
    if (value == null) return null;
    int parsed = QueryParameters.integer("revision", value);
    if (parsed < 1) {
      throw new RequestValidation(
          "greater_than_equal",
          "query",
          "revision",
          "Input should be greater than or equal to 1",
          value,
          Map.of("ge", 1));
    }
    return parsed;
  }

  /** 候选配图：媒体类型由读取层给出，响应不带 Content-Disposition。 */
  @GetMapping("/question-candidates/{candidate_id}/figures/{artifact_id}")
  public ResponseEntity<StreamingResponseBody> candidateFigure(
      HttpServletRequest request,
      @PathVariable("candidate_id") String candidateId,
      @PathVariable("artifact_id") String artifactId) {
    UUID candidate = UuidParameter.parse(candidateId, "candidate_id");
    UUID artifact = UuidParameter.parse(artifactId, "artifact_id");
    return file(request, assets.openCandidateFigure(candidate, artifact));
  }

  /** 组装文件响应：先算好全部响应头，再决定是否只发一个区间。 */
  private static ResponseEntity<StreamingResponseBody> file(
      HttpServletRequest request, AssetAccessService.Served served) {
    OpenedAsset opened = served.opened();
    AuthorizedAsset asset = served.asset();
    long size = opened.length();

    long start = 0;
    long end = size - 1;
    HttpStatus status = HttpStatus.OK;
    String rangeHeader = request.getHeader(HttpHeaders.RANGE);
    if (rangeHeader != null) {
      long[] parsed = parseRange(rangeHeader, size);
      if (parsed == null) {
        return malformedRange(opened);
      }
      if (parsed.length == 0) {
        return unsatisfiableRange(opened, size);
      }
      start = parsed[0];
      end = parsed[1];
      status = HttpStatus.PARTIAL_CONTENT;
    }

    long length = size == 0 ? 0 : end - start + 1;
    ResponseEntity.BodyBuilder builder =
        ResponseEntity.status(status)
            .header(HttpHeaders.CONTENT_TYPE, asset.mimeType())
            .header(HttpHeaders.ACCEPT_RANGES, "bytes")
            .header(HttpHeaders.ETAG, AssetHeaders.etag(opened.lastModified(), size))
            .header(HttpHeaders.LAST_MODIFIED, AssetHeaders.lastModified(opened.lastModified()))
            .contentLength(length);
    if (served.disposition() != null) {
      builder.header(
          HttpHeaders.CONTENT_DISPOSITION,
          AssetHeaders.contentDisposition(asset.displayFilename(), served.disposition()));
    }
    if (status == HttpStatus.PARTIAL_CONTENT) {
      builder.header(HttpHeaders.CONTENT_RANGE, "bytes " + start + "-" + end + "/" + size);
    }
    long from = start;
    long count = length;
    StreamingResponseBody body =
        output -> {
          try (opened) {
            opened.transferRange(from, count, output);
          }
        };
    return builder.body(body);
  }

  /** 畸形 Range：与 Starlette 一样回 400 纯文本。 */
  private static ResponseEntity<StreamingResponseBody> malformedRange(OpenedAsset opened) {
    closeQuietly(opened);
    return ResponseEntity.status(HttpStatus.BAD_REQUEST)
        .header(HttpHeaders.CONTENT_TYPE, "text/plain; charset=utf-8")
        .body(output -> output.write("Malformed range header".getBytes(StandardCharsets.UTF_8)));
  }

  /** 不可满足的 Range：回 416 并带上总长度。 */
  private static ResponseEntity<StreamingResponseBody> unsatisfiableRange(
      OpenedAsset opened, long size) {
    closeQuietly(opened);
    return ResponseEntity.status(HttpStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
        .header(HttpHeaders.CONTENT_TYPE, "text/plain; charset=utf-8")
        .header(HttpHeaders.CONTENT_RANGE, "bytes */" + size)
        .body(output -> {});
  }

  private static void closeQuietly(OpenedAsset opened) {
    try {
      opened.close();
    } catch (IOException ignored) {
      // 失败路径上关句柄的异常不改变响应。
    }
  }

  /**
   * 解析单区间 Range。
   *
   * @return {@code null} 表示畸形；空数组表示不可满足；否则是 {@code [start, end]}
   */
  private static long[] parseRange(String header, long size) {
    if (!header.startsWith("bytes=")) return null;
    String spec = header.substring("bytes=".length()).strip();
    if (spec.isEmpty() || spec.contains(",")) return null;
    int dash = spec.indexOf('-');
    if (dash < 0) return null;
    String head = spec.substring(0, dash).strip();
    String tail = spec.substring(dash + 1).strip();
    try {
      if (head.isEmpty()) {
        long suffix = Long.parseLong(tail);
        if (suffix <= 0 || size == 0) return new long[0];
        long start = Math.max(0, size - suffix);
        return new long[] {start, size - 1};
      }
      long start = Long.parseLong(head);
      if (start >= size) return new long[0];
      long end = tail.isEmpty() ? size - 1 : Math.min(Long.parseLong(tail), size - 1);
      if (end < start) return new long[0];
      return new long[] {start, end};
    } catch (NumberFormatException error) {
      return null;
    }
  }
}
