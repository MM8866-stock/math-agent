/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/AssetController.java）。 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.AssetAccessService;
import com.mathagent.backend.integration.storage.AuthorizedAsset;
import com.mathagent.backend.integration.storage.OpenedAsset;
import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestMapping;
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
