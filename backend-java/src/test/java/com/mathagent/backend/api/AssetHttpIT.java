/** 模块职责：Java 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/api/AssetHttpIT.java）。 */
package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;

import com.mathagent.backend.support.IsolatedHttp;
import java.net.http.HttpResponse;
import java.util.List;
import org.junit.jupiter.api.Test;

/**
 * S2-08 资产读取入口的真实 HTTP 契约：papers-03 试卷标准 PDF。
 *
 * <p>文件响应的字节与响应头都必须与 Python 参考一致，因此这里逐项比较状态、选定响应头与 body 摘要，而不是只看状态码。 夹具用 {@code papers-read-v2}：P1
 * 关联了固定 PDF，P2 与 P3 没有。
 */
class AssetHttpIT {
  /** 夹具里关联了标准 PDF 的试卷。 */
  private static final String WITH_PDF = "20000000-0000-0000-0000-000000000001";

  /** 夹具里存在但没有标准文件的试卷。 */
  private static final String WITHOUT_PDF = "20000000-0000-0000-0000-000000000002";

  /** 夹具里不存在的试卷。 */
  private static final String ABSENT = "20000000-0000-0000-0000-0000000000ff";

  /** 与 Python FileResponse 一致、必须逐字节相同的响应头。 */
  private static final List<String> COMPARED_HEADERS =
      List.of(
          "content-type",
          "content-disposition",
          "content-length",
          "etag",
          "last-modified",
          "accept-ranges");

  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void standardPdfMatchesPythonHeadersAndBytes() throws Exception {
    String path = "/api/v1/papers/" + WITH_PDF + "/standard-pdf";
    HttpResponse<byte[]> reference =
        http.binary(IsolatedHttp.PYTHON, path, IsolatedHttp.CREATOR, "user");
    HttpResponse<byte[]> candidate =
        http.binary(IsolatedHttp.JAVA, path, IsolatedHttp.CREATOR, "user");

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    for (String name : COMPARED_HEADERS) {
      assertEquals(
          IsolatedHttp.header(reference, name),
          IsolatedHttp.header(candidate, name),
          "header=" + name);
    }
    // 文件名带中文与百分号，Content-Disposition 必须走 RFC 5987 分支而不是原样引用。
    assertNotNull(IsolatedHttp.header(candidate, "content-disposition"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void standardPdfRangeMatchesPython() throws Exception {
    String path = "/api/v1/papers/" + WITH_PDF + "/standard-pdf";
    HttpResponse<byte[]> reference =
        http.binary(IsolatedHttp.PYTHON, path, IsolatedHttp.CREATOR, "user", "Range", "bytes=0-9");
    HttpResponse<byte[]> candidate =
        http.binary(IsolatedHttp.JAVA, path, IsolatedHttp.CREATOR, "user", "Range", "bytes=0-9");

    assertEquals(206, reference.statusCode(), new String(reference.body()));
    assertEquals(206, candidate.statusCode(), new String(candidate.body()));
    for (String name : List.of("content-type", "content-range", "content-length")) {
      assertEquals(
          IsolatedHttp.header(reference, name),
          IsolatedHttp.header(candidate, name),
          "header=" + name);
    }
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void standardPdfWithoutFileIs404() throws Exception {
    var body =
        http.both(
            "/api/v1/papers/" + WITHOUT_PDF + "/standard-pdf", IsolatedHttp.CREATOR, "user", 404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals("Paper standard PDF not found", body.path("error").path("message").asText());
  }

  @Test
  void standardPdfUnknownPaperIs404() throws Exception {
    var body =
        http.both("/api/v1/papers/" + ABSENT + "/standard-pdf", IsolatedHttp.CREATOR, "user", 404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals("Paper not found", body.path("error").path("message").asText());
  }

  @Test
  void standardPdfWithoutTokenIs401() throws Exception {
    var response =
        http.request(IsolatedHttp.JAVA, "/api/v1/papers/" + WITH_PDF + "/standard-pdf", null, null);
    assertEquals(401, response.statusCode());
  }

  @Test
  void unknownRouteUnderPermittedPrefixMatchesPython() throws Exception {
    // 未匹配路由在 Python 侧是 404 + {"detail": "Not Found"}；落到兜底 500 就是契约分歧。
    // 路径取在已放行的 /papers/** 前缀下，才能走到路由层而不是被安全链拦下。
    var body =
        http.both("/api/v1/papers/" + WITH_PDF + "/no-such-sub", IsolatedHttp.CREATOR, "user", 404);
    assertEquals("Not Found", body.path("detail").asText());
  }
}
