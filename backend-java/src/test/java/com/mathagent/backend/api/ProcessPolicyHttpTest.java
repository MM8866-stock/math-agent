/** 模块职责：真实 MVC/安全链/服务的离线契约测试，仅查询层使用替身；不是真实 HTTP 或数据库 IT。 */
package com.mathagent.backend.api;

import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

import com.mathagent.backend.application.ProcessPolicyService;
import com.mathagent.backend.persistence.ProcessPolicyQueries;
import com.mathagent.backend.security.SecurityConfig;
import com.nimbusds.jose.jwk.source.ImmutableSecret;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import javax.crypto.spec.SecretKeySpec;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest;
import org.springframework.context.annotation.Import;
import org.springframework.http.MediaType;
import org.springframework.security.oauth2.jose.jws.MacAlgorithm;
import org.springframework.security.oauth2.jwt.*;
import org.springframework.test.context.TestPropertySource;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;

@WebMvcTest(ProcessPolicyController.class)
@Import({SecurityConfig.class, ProcessPolicyService.class})
@TestPropertySource(properties = "JWT_SECRET=test-only-key-with-more-than-32-bytes-123")
class ProcessPolicyHttpTest {
  static final String BASE = "/api/v1/settings/process-policies";
  static final UUID ACTOR = UUID.randomUUID();
  static final Map<String, Object> VALUES =
      Map.of(
          "temperature",
          0.0,
          "top_p",
          1.0,
          "max_output_tokens",
          32768,
          "timeout_seconds",
          600,
          "max_input_chars",
          200000,
          "max_attempts",
          1,
          "response_format",
          "json_object",
          "prompt_version",
          "pipeline-defined");
  @Autowired MockMvc mvc;
  @MockitoBean ProcessPolicyQueries queries;

  String token(String role) {
    var key =
        new SecretKeySpec(
            "test-only-key-with-more-than-32-bytes-123".getBytes(StandardCharsets.UTF_8),
            "HmacSHA256");
    var claims =
        JwtClaimsSet.builder()
            .claim("user_id", ACTOR.toString())
            .claim("role", role)
            .expiresAt(Instant.now().plusSeconds(300))
            .build();
    return "Bearer "
        + new NimbusJwtEncoder(new ImmutableSecret<>(key))
            .encode(JwtEncoderParameters.from(JwsHeader.with(MacAlgorithm.HS256).build(), claims))
            .getTokenValue();
  }

  ProcessPolicyQueries.Current row(String purpose) {
    return new ProcessPolicyQueries.Current(
        UUID.randomUUID(),
        purpose,
        1,
        VALUES,
        "migration:layout-approved",
        OffsetDateTime.parse("2026-10-10T00:00:00Z"));
  }

  @Test
  void anonymousAndNonAdminAreRejectedBeforeReading() throws Exception {
    mvc.perform(get(BASE)).andExpect(status().isUnauthorized());
    mvc.perform(get(BASE).header("Authorization", token("user")))
        .andExpect(status().isForbidden())
        .andExpect(jsonPath("$.error.code").value("PERMISSION_DENIED"));
    mvc.perform(
            patch(BASE + "/question_layout")
                .header("Authorization", token("user"))
                .contentType(MediaType.APPLICATION_JSON)
                .content("{\"version\":1,\"parameters\":{}}"))
        .andExpect(status().isForbidden())
        .andExpect(jsonPath("$.error.code").value("PERMISSION_DENIED"));
    verifyNoInteractions(queries);
  }

  @Test
  void getReturnsExactDtoAndMissingInitializationDoesNotWrite() throws Exception {
    when(queries.current("question_layout")).thenReturn(row("question_layout"));
    mvc.perform(get(BASE + "/question_layout").header("Authorization", token("admin")))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.length()").value(7))
        .andExpect(jsonPath("$.parameters.max_input_chars").value(200000))
        .andExpect(jsonPath("$.fixed_parameters.max_attempts").value(1))
        .andExpect(jsonPath("$.editable_fields.length()").value(2))
        .andExpect(jsonPath("$.created_at").value("2026-10-10T00:00:00Z"));
    mvc.perform(get(BASE + "/metadata_analyze").header("Authorization", token("admin")))
        .andExpect(status().isServiceUnavailable())
        .andExpect(jsonPath("$.error.code").value("CONFIG_UNAVAILABLE"));
    verify(queries).current("question_layout");
    verify(queries).current("metadata_analyze");
    verifyNoMoreInteractions(queries);
  }

  @Test
  void listIsArrayAndUnknownPurposeHasNoQueries() throws Exception {
    when(queries.currentRows())
        .thenReturn(ProcessPolicyService.PURPOSES.stream().sorted().map(this::row).toList());
    mvc.perform(get(BASE).header("Authorization", token("admin")))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.length()").value(9))
        .andExpect(jsonPath("$[0].purpose").value("metadata_analyze"));
    mvc.perform(get(BASE + "/question_embedding").header("Authorization", token("admin")))
        .andExpect(status().isNotFound());
    verify(queries).currentRows();
    verifyNoMoreInteractions(queries);
  }

  @Test
  void patchRoundTripUsesVersionedServiceAndLeavesOtherParameters() throws Exception {
    var old = row("question_layout");
    when(queries.lockCurrent("question_layout")).thenReturn(old);
    when(queries.insert(
            eq("question_layout"), eq(2), anyMap(), eq(old.initializationSource()), eq(ACTOR)))
        .thenAnswer(
            invocation ->
                new ProcessPolicyQueries.Current(
                    UUID.randomUUID(),
                    "question_layout",
                    2,
                    invocation.getArgument(2),
                    old.initializationSource(),
                    old.createdAt()));
    mvc.perform(
            patch(BASE + "/question_layout")
                .header("Authorization", token("admin"))
                .contentType(MediaType.APPLICATION_JSON)
                .content("{\"version\":1,\"parameters\":{\"timeout_seconds\":500}}"))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.version").value(2))
        .andExpect(jsonPath("$.parameters.timeout_seconds").value(500))
        .andExpect(jsonPath("$.parameters.max_input_chars").value(200000))
        .andExpect(jsonPath("$.parameters.max_output_tokens").doesNotExist());
    verify(queries).retire(old.id());
    verify(queries).appendAudit(any(), eq(ACTOR), eq("admin"), any(), eq("question_layout"), eq(2));
  }

  @Test
  void staleVersionAndReadonlyAre409And422() throws Exception {
    when(queries.lockCurrent("question_layout")).thenReturn(row("question_layout"));
    mvc.perform(
            patch(BASE + "/question_layout")
                .header("Authorization", token("admin"))
                .contentType(MediaType.APPLICATION_JSON)
                .content("{\"version\":2,\"parameters\":{}}"))
        .andExpect(status().isConflict())
        .andExpect(jsonPath("$.error.details.current_version").value(1));
    for (String value :
        List.of(
            "{\"max_attempts\":2}",
            "{\"max_input_chars\":200001}",
            "{\"api_path\":\"/chat\"}",
            "{\"temperature\":true}")) {
      mvc.perform(
              patch(BASE + "/question_layout")
                  .header("Authorization", token("admin"))
                  .contentType(MediaType.APPLICATION_JSON)
                  .content("{\"version\":1,\"parameters\":" + value + "}"))
          .andExpect(status().isUnprocessableEntity());
    }
    verify(queries, never()).retire(any());
  }

  @Test
  void malformedBodyDoesNotReachDatabase() throws Exception {
    for (String body :
        List.of(
            "{}",
            "{\"version\":true,\"parameters\":{}}",
            "{\"version\":4294967297,\"parameters\":{}}",
            "{\"version\":1.0,\"parameters\":{}}",
            "{\"version\":1,\"parameters\":null}",
            "{\"version\":1,\"parameters\":{},\"extra\":1}")) {
      mvc.perform(
              patch(BASE + "/question_layout")
                  .header("Authorization", token("admin"))
                  .contentType(MediaType.APPLICATION_JSON)
                  .content(body))
          .andExpect(status().isUnprocessableEntity());
    }
    verifyNoInteractions(queries);
  }
}
