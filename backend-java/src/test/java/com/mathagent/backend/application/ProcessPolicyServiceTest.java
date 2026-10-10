/** 模块职责：流程 PATCH 的 mock 查询单元测试；不占用共享测试库。 */
package com.mathagent.backend.application;

import static org.junit.jupiter.api.Assertions.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.persistence.ProcessPolicyQueries;
import com.mathagent.backend.security.JwtIdentity;
import java.time.OffsetDateTime;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.context.SecurityContextHolder;

class ProcessPolicyServiceTest {
  final ProcessPolicyQueries queries = mock(ProcessPolicyQueries.class);
  final ProcessPolicyService service = new ProcessPolicyService(queries);
  final UUID actorId = UUID.randomUUID();
  final UUID oldId = UUID.randomUUID();
  final UUID newId = UUID.randomUUID();
  static final String PURPOSE = "question_layout";
  static final OffsetDateTime CREATED = OffsetDateTime.parse("2026-10-10T00:00:00Z");
  static final List<String> PURPOSES =
      List.of(
          "question_split",
          "question_layout",
          "question_extract_vision",
          "question_extract_text",
          "question_recognize_independent",
          "question_recognition_compare",
          "question_recognition_recheck",
          "metadata_analyze",
          "metadata_review");

  @BeforeEach
  void login() {
    login("admin");
  }

  void login(String role) {
    SecurityContextHolder.getContext()
        .setAuthentication(
            new UsernamePasswordAuthenticationToken(
                new JwtIdentity.Identity(actorId, role), null, List.of()));
  }

  @AfterEach
  void logout() {
    SecurityContextHolder.clearContext();
  }

  static Map<String, Object> values(String purpose) {
    boolean flexible = purpose.equals("question_split") || purpose.startsWith("metadata_");
    return Map.of(
        "max_input_chars",
        200000,
        "timeout_seconds",
        600,
        "max_output_tokens",
        32768,
        "temperature",
        0.0,
        "top_p",
        1.0,
        "max_attempts",
        flexible ? 2 : 1,
        "response_format",
        "json_object",
        "prompt_version",
        purpose.startsWith("metadata_")
            ? "metadata-v1"
            : purpose.equals("question_split") ? "split-v3" : "pipeline-defined");
  }

  ProcessPolicyQueries.Current row(String purpose) {
    return new ProcessPolicyQueries.Current(
        oldId, purpose, 4, values(purpose), "migration:legacy", CREATED);
  }

  void stubUpdate(String purpose) {
    when(queries.lockCurrent(purpose)).thenReturn(row(purpose));
    when(queries.insert(eq(purpose), eq(5), anyMap(), eq("migration:legacy"), eq(actorId)))
        .thenAnswer(
            invocation ->
                new ProcessPolicyQueries.Current(
                    newId,
                    purpose,
                    5,
                    new LinkedHashMap<>(invocation.getArgument(2)),
                    "migration:legacy",
                    CREATED.plusDays(1)));
  }

  @Test
  void patchPreservesPartialFieldsRetiresAndAuditsInOneTransaction() throws Exception {
    stubUpdate(PURPOSE);
    var dto =
        service.patch(PURPOSE, Map.of("version", 4, "parameters", Map.of("timeout_seconds", 500)));
    assertEquals(5, dto.version());
    var expected = new LinkedHashMap<>(values(PURPOSE));
    expected.put("timeout_seconds", 500);
    assertEquals(expected, dto.parameters());
    assertEquals(values(PURPOSE), row(PURPOSE).parameters());
    assertEquals("migration:legacy", dto.initializationSource());
    var order = inOrder(queries);
    order.verify(queries).lockScope(6_210_040_001L);
    order.verify(queries).lockCurrent(PURPOSE);
    order.verify(queries).retire(oldId);
    order.verify(queries).insert(PURPOSE, 5, expected, "migration:legacy", actorId);
    var changes = ArgumentCaptor.forClass(String.class);
    order
        .verify(queries)
        .appendAudit(eq(newId), eq(actorId), eq("admin"), changes.capture(), eq(PURPOSE), eq(5));
    assertEquals(
        new ObjectMapper().readTree("{\"timeout_seconds\":{\"old\":600,\"new\":500}}"),
        new ObjectMapper().readTree(changes.getValue()));
    verifyNoMoreInteractions(queries);
  }

  @Test
  void staleVersionAndNoopNeverWrite() {
    when(queries.lockCurrent(PURPOSE)).thenReturn(row(PURPOSE));
    var conflict =
        assertThrows(
            ProcessPolicyService.VersionConflict.class,
            () ->
                service.patch(
                    PURPOSE, Map.of("version", 3, "parameters", Map.of("timeout_seconds", 500))));
    assertEquals(4, conflict.currentVersion());
    assertEquals(4, service.patch(PURPOSE, Map.of("version", 4, "parameters", Map.of())).version());
    verify(queries, never()).retire(any());
    verify(queries, never()).insert(any(), anyInt(), anyMap(), any(), any());
    verify(queries, never()).appendAudit(any(), any(), any(), any(), any(), anyInt());
  }

  @Test
  void regionReadOnlyUnknownAndOutOfRangeParametersRejectWithoutWrites() {
    when(queries.lockCurrent(PURPOSE)).thenReturn(row(PURPOSE));
    for (Map<String, Object> patch :
        List.<Map<String, Object>>of(
            Map.of("temperature", .7),
            Map.of("top_p", .8),
            Map.of("max_attempts", 2),
            Map.of("response_format", "text"),
            Map.of("prompt_version", "new"),
            Map.of("api_path", "/chat"),
            Map.of("max_input_chars", 999),
            Map.of("max_input_chars", 200001),
            Map.of("max_output_tokens", 255),
            Map.of("max_output_tokens", 32769),
            Map.of("timeout_seconds", 4),
            Map.of("timeout_seconds", 601),
            Map.of("timeout_seconds", true),
            Map.of("timeout_seconds", "600"),
            Map.of("timeout_seconds", 600.0),
            Map.of("max_input_chars", 4294991296L),
            Map.of("temperature", Double.NaN))) {
      assertThrows(
          ProcessPolicyService.InvalidParameters.class,
          () -> service.patch(PURPOSE, Map.of("version", 4, "parameters", patch)),
          patch.toString());
    }
    verify(queries, never()).retire(any());
    verify(queries, never()).insert(any(), anyInt(), anyMap(), any(), any());
  }

  @Test
  void splitAndMetadataKeepTheirPreexistingAdjustableSamplingAndAttempts() {
    for (String purpose : List.of("question_split", "metadata_analyze", "metadata_review")) {
      stubUpdate(purpose);
      var dto =
          service.patch(
              purpose,
              Map.of(
                  "version",
                  4,
                  "parameters",
                  Map.of("temperature", .7, "top_p", .8, "max_attempts", 5)));
      assertEquals(.7, dto.parameters().get("temperature"));
      assertEquals(5, dto.parameters().get("max_attempts"));
      assertTrue(dto.editableFields().containsAll(List.of("temperature", "top_p", "max_attempts")));
      assertEquals("json_object", dto.fixedParameters().get("response_format"));
    }
  }

  @Test
  void everyPurposeAcceptsExactLowerBoundsAndSharesPythonLockIndex() {
    for (int index = 0; index < PURPOSES.size(); index++) {
      String purpose = PURPOSES.get(index);
      stubUpdate(purpose);
      var dto =
          service.patch(
              purpose,
              Map.of(
                  "version",
                  4,
                  "parameters",
                  Map.of("max_input_chars", 1000, "timeout_seconds", 5, "max_output_tokens", 256)));
      assertEquals(1000, dto.parameters().get("max_input_chars"));
      assertEquals(5, dto.parameters().get("timeout_seconds"));
      assertEquals(256, dto.parameters().get("max_output_tokens"));
      verify(queries).lockScope(6_210_040_000L + index);
    }
  }

  @Test
  void fixedFieldsMayBeEchoedWithoutCreatingAVersionAndNumericFormIsNotAChange() {
    when(queries.lockCurrent(PURPOSE)).thenReturn(row(PURPOSE));
    var dto =
        service.patch(
            PURPOSE,
            Map.of(
                "version",
                4,
                "parameters",
                Map.of(
                    "temperature",
                    0,
                    "top_p",
                    1,
                    "max_attempts",
                    1,
                    "response_format",
                    "json_object",
                    "prompt_version",
                    "pipeline-defined")));
    assertEquals(4, dto.version());
    verify(queries, never()).retire(any());
    verify(queries, never()).appendAudit(any(), any(), any(), any(), any(), anyInt());
  }

  @Test
  void transactionAnnotationsKeepReadsReadOnlyAndWritesAtomic() throws Exception {
    var type = org.springframework.transaction.annotation.Transactional.class;
    assertTrue(
        ProcessPolicyService.class.getMethod("get", String.class).getAnnotation(type).readOnly());
    assertTrue(ProcessPolicyService.class.getMethod("list").getAnnotation(type).readOnly());
    assertFalse(
        ProcessPolicyService.class
            .getMethod("patch", String.class, Map.class)
            .getAnnotation(type)
            .readOnly());
    stubUpdate(PURPOSE);
    when(queries.insert(eq(PURPOSE), anyInt(), anyMap(), anyString(), any()))
        .thenThrow(new IllegalStateException("simulated insert failure"));
    assertThrows(
        IllegalStateException.class,
        () ->
            service.patch(
                PURPOSE, Map.of("version", 4, "parameters", Map.of("timeout_seconds", 500))));
    verify(queries, never()).appendAudit(any(), any(), any(), any(), any(), anyInt());
  }

  @Test
  void getAndListArePureReadsOfAllNinePurposesWithoutInitializingRows() {
    when(queries.current(PURPOSE)).thenReturn(row(PURPOSE));
    when(queries.currentRows()).thenReturn(PURPOSES.stream().sorted().map(this::row).toList());
    var dto = service.get(PURPOSE);
    assertEquals(
        List.of("max_output_tokens", "timeout_seconds", "max_input_chars"), dto.editableFields());
    assertEquals(1, dto.fixedParameters().get("max_attempts"));
    assertEquals(9, service.list().size());
    verify(queries).current(PURPOSE);
    verify(queries).currentRows();
    verifyNoMoreInteractions(queries);
  }

  @Test
  void missingRowsNeverGetSeeded() {
    assertThrows(ProcessPolicyService.Unavailable.class, () -> service.get(PURPOSE));
    assertThrows(ProcessPolicyService.Unavailable.class, () -> service.list());
    verify(queries).current(PURPOSE);
    verify(queries).currentRows();
    verifyNoMoreInteractions(queries);
  }

  @Test
  void unauthorizedOrMissingIdentityNeverTouchesQueries() {
    for (String role : List.of("user", "viewer")) {
      login(role);
      assertThrows(ReviewPolicyService.AdminRequired.class, service::list);
      assertThrows(ReviewPolicyService.AdminRequired.class, () -> service.get(PURPOSE));
      assertThrows(
          ReviewPolicyService.AdminRequired.class,
          () -> service.patch(PURPOSE, Map.of("version", 4, "parameters", Map.of())));
    }
    logout();
    assertThrows(ReviewPolicyService.AdminRequired.class, service::list);
    verifyNoInteractions(queries);
  }
}
