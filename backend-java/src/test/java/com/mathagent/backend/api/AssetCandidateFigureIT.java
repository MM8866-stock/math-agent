/**
 * 模块职责：Java
 * 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/api/AssetCandidateFigureIT.java）。
 */
package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

import com.mathagent.backend.support.IsolatedHttp;
import java.net.http.HttpResponse;
import org.junit.jupiter.api.Test;

/**
 * S2-08 候选配图入口的真实 HTTP 契约：reviews-12。
 *
 * <p>夹具 {@code stage2-assets-v1} 的候选 {@code 80000000-…-0201} 只登记了一张配图 {@code
 * 70000000-…-0205}；同一任务的其它产物（题图那几条）都不在候选的 figures 里，因此必须 404 —— 这正是 「产物存在但没登记到这个候选上」的区分点。
 */
class AssetCandidateFigureIT {
  private static final String CANDIDATE = "80000000-0000-0000-0000-000000000201";

  /** 候选 figures 里登记的那张。 */
  private static final String LISTED = "70000000-0000-0000-0000-000000000205";

  /** 同一任务里存在、但没有登记到这个候选上的产物。 */
  private static final String UNLISTED = "70000000-0000-0000-0000-000000000201";

  private static final String ABSENT_CANDIDATE = "80000000-0000-0000-0000-0000000002ff";

  private final IsolatedHttp http = new IsolatedHttp();

  @Test
  void candidateFigureMatchesPythonBytesAndHeaders() throws Exception {
    HttpResponse<byte[]> reference = get(IsolatedHttp.PYTHON, CANDIDATE, LISTED);
    HttpResponse<byte[]> candidate = get(IsolatedHttp.JAVA, CANDIDATE, LISTED);

    assertEquals(200, reference.statusCode(), new String(reference.body()));
    assertEquals(200, candidate.statusCode(), new String(candidate.body()));
    assertEquals("image/png", IsolatedHttp.header(candidate, "content-type"));
    // Python 侧是内存 Response，没有 Content-Disposition；Java 不得擅自补上。
    assertNull(IsolatedHttp.header(reference, "content-disposition"));
    assertNull(IsolatedHttp.header(candidate, "content-disposition"));
    assertEquals(IsolatedHttp.sha256(reference.body()), IsolatedHttp.sha256(candidate.body()));
  }

  @Test
  void artifactNotListedOnTheCandidateIs404() throws Exception {
    var body = http.both(path(CANDIDATE, UNLISTED), IsolatedHttp.CREATOR, "user", 404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals(
        "Candidate source evidence not found", body.path("error").path("message").asText());
  }

  @Test
  void unknownCandidateIs404() throws Exception {
    var body = http.both(path(ABSENT_CANDIDATE, LISTED), IsolatedHttp.CREATOR, "user", 404);
    assertEquals("RESOURCE_NOT_FOUND", body.path("error").path("code").asText());
    assertEquals(
        "Candidate source evidence not found", body.path("error").path("message").asText());
  }

  private HttpResponse<byte[]> get(int port, String candidateId, String artifactId)
      throws Exception {
    return http.binary(port, path(candidateId, artifactId), IsolatedHttp.CREATOR, "user");
  }

  private static String path(String candidateId, String artifactId) {
    return "/api/v1/question-candidates/" + candidateId + "/figures/" + artifactId;
  }
}
