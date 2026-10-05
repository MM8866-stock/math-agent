/** 模块职责：Java 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/api/AssetBundleIT.java）。 */
package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

import com.mathagent.backend.support.IsolatedHttp;
import java.net.http.HttpResponse;
import org.junit.jupiter.api.Test;

/**
 * S2-08 逐题裁剪 PDF 入口的真实 HTTP 契约：imports-19。
 *
 * <p>夹具 {@code stage2-assets-v1} 的 job 带着一份确认材料，题目键 {@code q-crop-1}。这条入口的拒绝路径按 Python 分三档：哈希命中不了任何
 * bundle 是「材料摘要与当前版本不一致」，修订号不符是「材料修订已过期」， 缺必填的 bundle_hash 是框架 422。
 */
class AssetBundleIT {
  private static final String JOB = "50000000-0000-0000-0000-000000000201";

  private static final String KEY = "q-crop-1";

  /** 夹具里确认材料的哈希。 */
  private static final String HASH =
      "3dc1fae83314d3b4ceaa71347455835c3c4b08f3961101514dafb09077246d7a";

  private static final String WRONG_HASH =
      "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff";

  private static final String PATH = "/api/v1/imports/" + JOB + "/bundles/" + KEY + "/pdf";

  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void bundlePdfMatchesPythonBytesAndHeaders() throws Exception {
    String path = PATH + "?bundle_hash=" + HASH;
    HttpResponse<byte[]> reference =
        http.binary(IsolatedHttp.PYTHON, path, IsolatedHttp.ADMIN, "admin");
    HttpResponse<byte[]> candidate =
        http.binary(IsolatedHttp.JAVA, path, IsolatedHttp.ADMIN, "admin");

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    assertEquals("application/pdf", IsolatedHttp.header(candidate, "content-type"));
    // Python 侧是内存 Response，没有 Content-Disposition；Java 不得擅自补上。
    assertNull(IsolatedHttp.header(reference, "content-disposition"));
    assertNull(IsolatedHttp.header(candidate, "content-disposition"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void bundlePdfWithUnknownHashIs409() throws Exception {
    var body = http.both(PATH + "?bundle_hash=" + WRONG_HASH, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals("材料摘要与当前版本不一致", body.path("error").path("message").asText());
  }

  @Test
  void bundlePdfWithStaleRevisionIs409() throws Exception {
    var body =
        http.both(PATH + "?bundle_hash=" + HASH + "&revision=99", IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals("材料修订已过期", body.path("error").path("message").asText());
  }

  /** 夹具里唯一候选的 ID（带 split_evidence 指向同一份材料包）。 */
  private static final String CANDIDATE = "80000000-0000-0000-0000-000000000201";

  /** 夹具里唯一片段的 ID。 */
  private static final String PART = "p0000000000000001";

  @Test
  void bundleImageMatchesPythonBytesAndHeaders() throws Exception {
    String path = PATH.replace("/pdf", "/images/" + PART) + "?bundle_hash=" + HASH;
    HttpResponse<byte[]> reference =
        http.binary(IsolatedHttp.PYTHON, path, IsolatedHttp.ADMIN, "admin");
    HttpResponse<byte[]> candidate =
        http.binary(IsolatedHttp.JAVA, path, IsolatedHttp.ADMIN, "admin");

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    assertEquals("image/png", IsolatedHttp.header(candidate, "content-type"));
    assertNull(IsolatedHttp.header(reference, "content-disposition"));
    assertNull(IsolatedHttp.header(candidate, "content-disposition"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void bundleImageWithUnknownPartIs404() throws Exception {
    var body =
        http.both(
            PATH.replace("/pdf", "/images/p00000000000000ff") + "?bundle_hash=" + HASH,
            IsolatedHttp.ADMIN,
            "admin",
            404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals("题目片段不存在", body.path("error").path("message").asText());
  }

  /** 夹具里唯一配图的 ID。 */
  private static final String FIGURE = "f0000000000000001";

  @Test
  void bundleFigureMatchesPythonBytesAndMagicMime() throws Exception {
    String path = PATH.replace("/pdf", "/figures/" + FIGURE) + "?bundle_hash=" + HASH;
    HttpResponse<byte[]> reference =
        http.binary(IsolatedHttp.PYTHON, path, IsolatedHttp.ADMIN, "admin");
    HttpResponse<byte[]> candidate =
        http.binary(IsolatedHttp.JAVA, path, IsolatedHttp.ADMIN, "admin");

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    // MIME 由字节魔数决定，不是文件行里的声明值。
    assertEquals("image/png", IsolatedHttp.header(candidate, "content-type"));
    assertNull(IsolatedHttp.header(reference, "content-disposition"));
    assertNull(IsolatedHttp.header(candidate, "content-disposition"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void bundleFigureWithUnknownIdIs404() throws Exception {
    var body =
        http.both(
            PATH.replace("/pdf", "/figures/f00000000000000ff") + "?bundle_hash=" + HASH,
            IsolatedHttp.ADMIN,
            "admin",
            404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals("配图不存在", body.path("error").path("message").asText());
  }

  @Test
  void confirmedBundleFigureWithoutHashMatchesPython() throws Exception {
    // 省略 bundle_hash 时取当前确认版本，响应同样由字节魔数决定 MIME。
    String path =
        "/api/v1/imports/" + JOB + "/question-source-bundles/" + KEY + "/figures/" + FIGURE;
    HttpResponse<byte[]> reference =
        http.binary(IsolatedHttp.PYTHON, path, IsolatedHttp.ADMIN, "admin");
    HttpResponse<byte[]> candidate =
        http.binary(IsolatedHttp.JAVA, path, IsolatedHttp.ADMIN, "admin");

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    assertEquals("image/png", IsolatedHttp.header(candidate, "content-type"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void confirmedBundleFigureWithWrongHashIs409() throws Exception {
    String path =
        "/api/v1/imports/"
            + JOB
            + "/question-source-bundles/"
            + KEY
            + "/figures/"
            + FIGURE
            + "?bundle_hash="
            + WRONG_HASH;
    var body = http.both(path, IsolatedHttp.ADMIN, "admin", 409);
    assertEquals("VERSION_CONFLICT", body.path("error").path("code").asText());
    assertEquals("材料摘要与当前版本不一致", body.path("error").path("message").asText());
  }

  @Test
  void candidateSourcePdfMatchesPython() throws Exception {
    String path = "/api/v1/question-candidates/" + CANDIDATE + "/source-materials/pdf";
    HttpResponse<byte[]> reference =
        http.binary(IsolatedHttp.PYTHON, path, IsolatedHttp.ADMIN, "admin");
    HttpResponse<byte[]> candidate =
        http.binary(IsolatedHttp.JAVA, path, IsolatedHttp.ADMIN, "admin");

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    assertEquals("application/pdf", IsolatedHttp.header(candidate, "content-type"));
    assertNull(IsolatedHttp.header(reference, "content-disposition"));
    assertNull(IsolatedHttp.header(candidate, "content-disposition"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void candidateSourcePartMatchesPython() throws Exception {
    String path = "/api/v1/question-candidates/" + CANDIDATE + "/source-materials/parts/" + PART;
    HttpResponse<byte[]> reference =
        http.binary(IsolatedHttp.PYTHON, path, IsolatedHttp.ADMIN, "admin");
    HttpResponse<byte[]> candidate =
        http.binary(IsolatedHttp.JAVA, path, IsolatedHttp.ADMIN, "admin");

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    assertEquals("image/png", IsolatedHttp.header(candidate, "content-type"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void candidateSourcePartWithBadIdIs400() throws Exception {
    // part_id 不是 UUID，非法形状按 400 而不是 404 处理。
    var body =
        http.both(
            "/api/v1/question-candidates/" + CANDIDATE + "/source-materials/parts/bad$id",
            IsolatedHttp.ADMIN,
            "admin",
            400);
    assertEquals("VALIDATION_ERROR", body.path("error").path("code").asText());
    assertEquals("Source part is invalid", body.path("error").path("message").asText());
  }

  @Test
  void questionPreviewMatchesPython() throws Exception {
    String path = "/api/v1/imports/" + JOB + "/regions/" + KEY + "/preview";
    HttpResponse<byte[]> reference =
        http.binary(IsolatedHttp.PYTHON, path, IsolatedHttp.ADMIN, "admin");
    HttpResponse<byte[]> candidate =
        http.binary(IsolatedHttp.JAVA, path, IsolatedHttp.ADMIN, "admin");

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    assertEquals("image/png", IsolatedHttp.header(candidate, "content-type"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void questionPreviewWithOutOfRangePartIs400() throws Exception {
    var body =
        http.both(
            "/api/v1/imports/" + JOB + "/regions/" + KEY + "/preview?part=7",
            IsolatedHttp.ADMIN,
            "admin",
            400);
    assertEquals("VALIDATION_ERROR", body.path("error").path("code").asText());
    assertEquals("裁剪片段不存在", body.path("error").path("message").asText());
  }

  @Test
  void questionPreviewWithUnknownKeyIs404() throws Exception {
    var body =
        http.both(
            "/api/v1/imports/" + JOB + "/regions/nope/preview", IsolatedHttp.ADMIN, "admin", 404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals("题目裁剪不存在", body.path("error").path("message").asText());
  }

  @Test
  void bundlePdfWithoutHashIs422() throws Exception {
    var response = http.request(IsolatedHttp.JAVA, PATH, IsolatedHttp.ADMIN, "admin");
    assertEquals(422, response.statusCode());
    assertEquals(
        422, http.request(IsolatedHttp.PYTHON, PATH, IsolatedHttp.ADMIN, "admin").statusCode());
  }
}
