/** 模块职责：Java 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/api/AssetFigureIT.java）。 */
package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;

import com.mathagent.backend.support.IsolatedHttp;
import java.net.http.HttpResponse;
import java.util.List;
import org.junit.jupiter.api.Test;

/**
 * S2-08 题图读取入口的真实 HTTP 契约：qfigures-01。
 *
 * <p>夹具 {@code stage2-assets-v1} 给 Q1 配了两张图：一张 {@code mineru_image} 原图，一张 {@code question_figure}
 * 需核来源与摘要。两条分支的响应头不同 —— 前者带 inline 文件名，后者不带 Content-Disposition —— 因此分别与 Python 逐项比较。
 */
class AssetFigureIT {
  /** 配了两张图的题目。 */
  private static final String WITH_FIGURES = "30000000-0000-0000-0000-000000000201";

  /** 夹具里没有任何题图引用的题目。 */
  private static final String WITHOUT_FIGURES = "30000000-0000-0000-0000-000000000202";

  /** Q1 的 mineru 原图产物。 */
  private static final String MINERU = "70000000-0000-0000-0000-000000000201";

  /** Q1 的 question_figure 产物。 */
  private static final String FIGURE = "70000000-0000-0000-0000-000000000202";

  private static final String ABSENT = "70000000-0000-0000-0000-0000000002ff";

  /** 来源元数据缺 bundle_hash 的 question_figure 产物。 */
  private static final String FIGURE_MISSING_SOURCE = "70000000-0000-0000-0000-000000000203";

  /** checksum 与 files.sha256 不符的 question_figure 产物。 */
  private static final String FIGURE_BAD_CHECKSUM = "70000000-0000-0000-0000-000000000204";

  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void mineruImageMatchesPythonHeadersAndBytes() throws Exception {
    HttpResponse<byte[]> reference = get(IsolatedHttp.PYTHON, WITH_FIGURES, MINERU);
    HttpResponse<byte[]> candidate = get(IsolatedHttp.JAVA, WITH_FIGURES, MINERU);

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    for (String name :
        List.of("content-type", "content-disposition", "content-length", "etag", "accept-ranges")) {
      assertEquals(
          IsolatedHttp.header(reference, name),
          IsolatedHttp.header(candidate, name),
          "header=" + name);
    }
    // 文件名是中文，Content-Disposition 必须走 RFC 5987 分支。
    assertNotNull(IsolatedHttp.header(candidate, "content-disposition"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void questionFigureHasNoContentDispositionInEitherImplementation() throws Exception {
    HttpResponse<byte[]> reference = get(IsolatedHttp.PYTHON, WITH_FIGURES, FIGURE);
    HttpResponse<byte[]> candidate = get(IsolatedHttp.JAVA, WITH_FIGURES, FIGURE);

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    assertEquals("image/png", IsolatedHttp.header(candidate, "content-type"));
    // 这一分支在 Python 侧是内存 Response，没有 Content-Disposition；Java 不得擅自补上。
    assertNull(IsolatedHttp.header(reference, "content-disposition"));
    assertNull(IsolatedHttp.header(candidate, "content-disposition"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void figureWithoutReferenceIs404() throws Exception {
    var body = http.both(path(WITHOUT_FIGURES, MINERU), IsolatedHttp.CREATOR, "user", 404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals("Question figure not found", body.path("error").path("message").asText());
  }

  @Test
  void unknownArtifactIs404() throws Exception {
    var body = http.both(path(WITH_FIGURES, ABSENT), IsolatedHttp.CREATOR, "user", 404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals("Question figure not found", body.path("error").path("message").asText());
  }

  @Test
  void figureWithIncompleteSourceMetadataIs409() throws Exception {
    // 来源元数据缺 bundle_hash：连字节都不该读，直接按校验失败拒绝。
    var body =
        http.both(path(WITH_FIGURES, FIGURE_MISSING_SOURCE), IsolatedHttp.CREATOR, "user", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals(
        "Question figure verification failed", body.path("error").path("message").asText());
  }

  @Test
  void figureWhoseChecksumDiffersFromTheFileIs409() throws Exception {
    var body =
        http.both(path(WITH_FIGURES, FIGURE_BAD_CHECKSUM), IsolatedHttp.CREATOR, "user", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals(
        "Question figure verification failed", body.path("error").path("message").asText());
  }

  private HttpResponse<byte[]> get(int port, String questionId, String artifactId)
      throws Exception {
    return http.binary(port, path(questionId, artifactId), IsolatedHttp.CREATOR, "user");
  }

  private static String path(String questionId, String artifactId) {
    return "/api/v1/questions/" + questionId + "/figures/" + artifactId;
  }
}
