/**
 * 模块职责：Java 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/api/RequestContractTest.java）。
 */
package com.mathagent.backend.api;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.clearInvocations;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.application.PaperDeletionService;
import com.mathagent.backend.application.PaperEditService;
import com.mathagent.backend.application.PaperService;
import com.mathagent.backend.integration.python.PythonCapabilitiesClient;
import com.mathagent.backend.persistence.PaperFilters;
import com.mathagent.backend.persistence.PaperQueries;
import com.mathagent.backend.security.SecurityConfig;
import com.nimbusds.jose.jwk.source.ImmutableSecret;
import jakarta.persistence.EntityManagerFactory;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.Base64;
import java.util.List;
import java.util.UUID;
import javax.crypto.spec.SecretKeySpec;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.ApplicationContext;
import org.springframework.context.annotation.Import;
import org.springframework.security.oauth2.jose.jws.MacAlgorithm;
import org.springframework.security.oauth2.jwt.JwsHeader;
import org.springframework.security.oauth2.jwt.JwtClaimsSet;
import org.springframework.security.oauth2.jwt.JwtEncoderParameters;
import org.springframework.security.oauth2.jwt.NimbusJwtEncoder;
import org.springframework.test.context.TestPropertySource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;

/** MockMvc 契约。不连接数据库，不能代替 S1-02 的真实 HTTP 或 S1-03 的 compare。 */
@WebMvcTest(PaperController.class)
@Import(SecurityConfig.class)
@TestPropertySource(properties = "JWT_SECRET=test-only-key-with-more-than-32-bytes-123")
class RequestContractTest {
  private static final String SECRET = "test-only-key-with-more-than-32-bytes-123";
  private static final UUID USER = UUID.fromString("11111111-1111-1111-1111-111111111111");
  private static final UUID MISSING = UUID.fromString("20000000-0000-0000-0000-000000000099");

  @Autowired MockMvc mvc;
  @Autowired ObjectMapper mapper;
  @Autowired ApplicationContext context;
  @MockBean PaperService service;
  @MockBean PaperEditService editService;
  @MockBean PaperDeletionService paperDeletionService;
  @MockBean PythonCapabilitiesClient client;

  private JsonNode contract;
  private String bearer;

  @BeforeEach
  void setUp() throws Exception {
    contract = mapper.readTree(getClass().getResourceAsStream("/contracts/stage1-http.json"));
    bearer = "Bearer " + token(USER.toString(), "user", Instant.now().plusSeconds(300));
    when(service.list(any()))
        .thenAnswer(
            call -> {
              PaperFilters filters = call.getArgument(0);
              return new PaperService.PageDto(List.of(), 0, filters.page(), filters.pageSize());
            });
  }

  @Test
  void webSliceDoesNotLoadPersistence() {
    assertEquals(0, context.getBeanNamesForType(PaperQueries.class).length);
    assertEquals(0, context.getBeanNamesForType(EntityManagerFactory.class).length);
  }

  @Test
  void paginationFrameworkSamplesKeepFieldValuesAndDoNotCallRepository() throws Exception {
    assertFramework422("/api/v1/papers?page=0", "page_zero");
    assertFramework422("/api/v1/papers?page=abc", "page_abc");
    assertFramework422("/api/v1/papers?page_size=101", "page_size_101");
    verifyNoInteractions(service);
  }

  @Test
  void pageWithoutUpperBoundStillReturnsEmptyOkPage() throws Exception {
    mvc.perform(get("/api/v1/papers").param("page", "101").header("Authorization", bearer))
        .andExpect(status().isOk());
    verify(service).list(new PaperFilters(null, null, null, null, null, null, null, 101, 20));
  }

  @Test
  void pageAboveJavaIntegerRangeKeepsPythonNumericContract() throws Exception {
    JsonNode result =
        body(
            mvc.perform(get("/api/v1/papers?page=2147483648").header("Authorization", bearer))
                .andExpect(status().isOk())
                .andReturn());
    assertEquals(2147483648L, result.get("page").longValue());
    verify(service)
        .list(new PaperFilters(null, null, null, null, null, null, null, 2147483648L, 20));
  }

  @Test
  void duplicateQueryUsesLastValueAndDoesNotReject() throws Exception {
    mvc.perform(
            get("/api/v1/papers")
                .param("page", "1")
                .param("page", "101")
                .header("Authorization", bearer))
        .andExpect(status().isOk());
    verify(service).list(new PaperFilters(null, null, null, null, null, null, null, 101, 20));

    clearInvocations(service);
    mvc.perform(
            get("/api/v1/papers")
                .param("page", "0")
                .param("page", "101")
                .header("Authorization", bearer))
        .andExpect(status().isOk());
    verify(service).list(new PaperFilters(null, null, null, null, null, null, null, 101, 20));

    clearInvocations(service);
    MvcResult rejected =
        mvc.perform(
                get("/api/v1/papers")
                    .param("page", "5")
                    .param("page", "0")
                    .header("Authorization", bearer))
            .andExpect(status().isUnprocessableEntity())
            .andReturn();
    assertEquals(contract.get("framework_422").get("page_zero"), body(rejected));
    verifyNoInteractions(service);

    clearInvocations(service);
    mvc.perform(
            get("/api/v1/papers")
                .param("page_size", "101")
                .param("page_size", "20")
                .header("Authorization", bearer))
        .andExpect(status().isOk());
    verify(service).list(new PaperFilters(null, null, null, null, null, null, null, 1, 20));

    clearInvocations(service);
    mvc.perform(
            get("/api/v1/papers").param("q", "a").param("q", "b").header("Authorization", bearer))
        .andExpect(status().isOk());
    verify(service).list(new PaperFilters("b", null, null, null, null, null, null, 1, 20));
  }

  @Test
  void leadingZeroAndExplicitPlusRemainValidIntegers() throws Exception {
    mvc.perform(get("/api/v1/papers").param("page", "01").header("Authorization", bearer))
        .andExpect(status().isOk());
    verify(service).list(new PaperFilters(null, null, null, null, null, null, null, 1, 20));
    clearInvocations(service);
    mvc.perform(get("/api/v1/papers").param("page", "+1").header("Authorization", bearer))
        .andExpect(status().isOk());
    verify(service).list(new PaperFilters(null, null, null, null, null, null, null, 1, 20));
  }

  @Test
  void invalidUuidIsFramework422AndDoesNotCallRepository() throws Exception {
    MvcResult result =
        mvc.perform(get("/api/v1/papers/not-a-uuid").header("Authorization", bearer))
            .andExpect(status().isUnprocessableEntity())
            .andReturn();
    assertEquals(contract.get("framework_422").get("uuid"), body(result));
    assertFalse(body(result).has("error"));
    verifyNoInteractions(service);
  }

  @Test
  void approvedAuthAndNotFoundEnvelopesOmitDetails() throws Exception {
    assertBusiness("/api/v1/papers", null, 401, "status_401");
    String expired = "Bearer " + token(USER.toString(), "user", Instant.now().minusSeconds(60));
    assertBusiness("/api/v1/papers", expired, 401, "status_401_expired");
    when(service.detail(MISSING)).thenThrow(new PaperService.PaperNotFound());
    assertBusiness("/api/v1/papers/" + MISSING, bearer, 404, "status_404");
    verify(service).detail(MISSING);
    verify(service, never()).list(any());
  }

  @Test
  void rejectedTokensStayInvalidTokenAndDoNotCallRepository() throws Exception {
    assertInvalidToken(null);
    assertInvalidToken("Bearer not-a-jwt");
    assertInvalidToken("Bearer " + unsignedNone());
    assertInvalidToken("Bearer " + token("not-a-uuid", "user", Instant.now().plusSeconds(300)));
    assertInvalidToken("Bearer " + token(USER.toString(), "root", Instant.now().plusSeconds(300)));
    verifyNoInteractions(service);
  }

  @Test
  void legalSuccessKeepsNullFields() throws Exception {
    OffsetDateTime created = OffsetDateTime.parse("2026-01-01T00:00:00Z");
    PaperDto paper =
        new PaperDto(
            USER,
            "契约样本乙",
            "local_upload",
            "math",
            null,
            null,
            null,
            null,
            null,
            null,
            null,
            0,
            null,
            1,
            created,
            created,
            new PaperDto.SourceInfo(null, null, null, null, null, null, null));
    when(service.detail(USER)).thenReturn(paper);
    JsonNode body =
        body(
            mvc.perform(get("/api/v1/papers/" + USER).header("Authorization", bearer))
                .andExpect(status().isOk())
                .andReturn());
    assertTrue(body.get("stage").isNull());
    assertTrue(body.get("grade").isNull());
    assertTrue(body.get("exam_year").isNull());
    assertTrue(body.get("region").isNull());
    assertTrue(body.get("source_citation").isNull());
    assertTrue(body.get("current_result_job_id").isNull());
    assertTrue(body.get("source_info").get("content_hash").isNull());
    assertTrue(body.get("source_info").get("standard_file_id").isNull());
    assertEquals(0, body.get("question_count").asInt());
    assertFalse(body.get("created_at").isNull());
    assertFalse(body.get("created_at").isNumber());
  }

  /** 断言框架级 422 与源 golden 样例逐字段一致。 */
  private void assertFramework422(String uri, String sample) throws Exception {
    MvcResult result =
        mvc.perform(get(uri).header("Authorization", bearer))
            .andExpect(status().isUnprocessableEntity())
            .andReturn();
    JsonNode body = body(result);
    assertEquals(contract.get("framework_422").get(sample), body);
    assertFalse(body.has("error"));
  }

  /** 断言业务错误信封与源 golden 样例一致。 */
  private void assertBusiness(String uri, String authorization, int status, String sample)
      throws Exception {
    var request = get(uri);
    if (authorization != null) request.header("Authorization", authorization);
    JsonNode body = body(mvc.perform(request).andExpect(status().is(status)).andReturn());
    assertEquals(contract.get("business_envelope").get(sample).get("body"), body);
    assertFalse(body.get("error").has("details"));
  }

  /** 断言令牌不可用时统一返回 INVALID_TOKEN，且不触碰仓库。 */
  private void assertInvalidToken(String authorization) throws Exception {
    var request = get("/api/v1/papers");
    if (authorization != null) request.header("Authorization", authorization);
    JsonNode body = body(mvc.perform(request).andExpect(status().isUnauthorized()).andReturn());
    assertEquals("INVALID_TOKEN", body.get("error").get("code").asText());
    assertTrue(body.get("error").get("request_id").isNull());
    assertFalse(body.get("error").has("details"));
    assertFalse(body.toString().contains(SECRET));
  }

  private JsonNode body(MvcResult result) throws Exception {
    return mapper.readTree(result.getResponse().getContentAsString(StandardCharsets.UTF_8));
  }

  private static String token(String userId, String role, Instant expiry) {
    var key = new SecretKeySpec(SECRET.getBytes(StandardCharsets.UTF_8), "HmacSHA256");
    var claims =
        JwtClaimsSet.builder()
            .claim("user_id", userId)
            .claim("role", role)
            .expiresAt(expiry)
            .build();
    return new NimbusJwtEncoder(new ImmutableSecret<>(key))
        .encode(JwtEncoderParameters.from(JwsHeader.with(MacAlgorithm.HS256).build(), claims))
        .getTokenValue();
  }

  private static String unsignedNone() {
    String header = b64("{\"alg\":\"none\",\"typ\":\"JWT\"}");
    String payload =
        b64(
            "{\"user_id\":\""
                + USER
                + "\",\"role\":\"user\",\"exp\":"
                + Instant.now().plusSeconds(3600).getEpochSecond()
                + "}");
    return header + "." + payload + ".";
  }

  private static String b64(String value) {
    return Base64.getUrlEncoder()
        .withoutPadding()
        .encodeToString(value.getBytes(StandardCharsets.UTF_8));
  }
}
