/** 模块职责：Java 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/api/PaperHttpTest.java）。 */
package com.mathagent.backend.api;

import static org.hamcrest.Matchers.*;
import static org.mockito.ArgumentMatchers.*;
import static org.mockito.Mockito.*;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.application.PaperDeletionService;
import com.mathagent.backend.application.PaperEditService;
import com.mathagent.backend.application.PaperService;
import com.mathagent.backend.persistence.PaperFilters;
import com.mathagent.backend.security.BearerFilter;
import com.mathagent.backend.security.JwtIdentity;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.setup.MockMvcBuilders;

/** 试卷 HTTP 切片契约：鉴权、分页校验、404 与内部错误兜底（standalone MockMvc，不连数据库）。 */
class PaperHttpTest {
  private final PaperService service = mock(PaperService.class);
  private final PaperEditService edits = mock(PaperEditService.class);
  private final PaperDeletionService deletions = mock(PaperDeletionService.class);
  private final JwtIdentity identity = mock(JwtIdentity.class);
  private MockMvc mvc;
  private static final UUID USER = UUID.randomUUID();

  @BeforeEach
  void setup() {
    var mapper = new ObjectMapper();
    mvc =
        MockMvcBuilders.standaloneSetup(new PaperController(service, edits, deletions))
            .setControllerAdvice(new ApiErrors())
            .addFilters(new BearerFilter(identity, mapper))
            .build();
    when(identity.read("valid")).thenReturn(new JwtIdentity.Identity(USER, "user"));
    when(identity.read("admin")).thenReturn(new JwtIdentity.Identity(USER, "admin"));
    when(service.list(any()))
        .thenAnswer(
            call -> {
              PaperFilters f = call.getArgument(0);
              return new PaperService.PageDto(List.of(), 0, f.page(), f.pageSize());
            });
  }

  @Test
  void healthAnonymousAndPapersRejectMissingMalformedAndBadTokens() throws Exception {
    mvc.perform(get("/api/v1/health"))
        .andExpect(status().isOk())
        .andExpect(content().json("{\"status\":\"ok\"}"));
    mvc.perform(get("/api/v1/papers"))
        .andExpect(status().isUnauthorized())
        .andExpect(jsonPath("$.error.code").value("INVALID_TOKEN"))
        .andExpect(jsonPath("$.error.request_id").value(nullValue()));
    mvc.perform(get("/api/v1/papers").header("Authorization", "bearer valid"))
        .andExpect(status().isUnauthorized());
    mvc.perform(get("/api/v1/papers").header("Authorization", "Bearer  "))
        .andExpect(status().isUnauthorized())
        .andExpect(jsonPath("$.error.message").value("Missing bearer token"));
    when(identity.read("bad"))
        .thenThrow(new com.mathagent.backend.security.InvalidTokenException("Invalid token"));
    mvc.perform(get("/api/v1/papers").header("Authorization", "Bearer bad"))
        .andExpect(status().isUnauthorized())
        .andExpect(content().string(not(containsString("secret"))));
    verifyNoInteractions(service);
  }

  @Test
  void validUserAdminAndPaginationValidationBeforeRepository() throws Exception {
    mvc.perform(get("/api/v1/papers").header("Authorization", "Bearer valid"))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.page_size").value(20));
    mvc.perform(
            get("/api/v1/papers")
                .header("Authorization", "Bearer admin")
                .param("page", "2")
                .param("page_size", "100")
                .param("subject", "")
                .param("exam_year", "2026")
                .param("source", ""))
        .andExpect(status().isOk())
        .andExpect(jsonPath("$.page").value(2));
    verify(service).list(new PaperFilters(null, "", null, 2026, null, null, "", 2, 100));
    for (String param : List.of("page", "page_size", "exam_year")) {
      mvc.perform(get("/api/v1/papers").header("Authorization", "Bearer valid").param(param, "nan"))
          .andExpect(status().isUnprocessableEntity())
          .andExpect(jsonPath("$.detail[0].type").value("int_parsing"));
    }
    mvc.perform(get("/api/v1/papers").header("Authorization", "Bearer valid").param("page", "0"))
        .andExpect(status().isUnprocessableEntity())
        .andExpect(jsonPath("$.detail[0].loc[1]").value("page"));
    mvc.perform(
            get("/api/v1/papers").header("Authorization", "Bearer valid").param("page_size", "101"))
        .andExpect(status().isUnprocessableEntity())
        .andExpect(jsonPath("$.detail[0].ctx.le").value(100));
    verify(service, times(2)).list(any());
  }

  @Test
  void detail404InvalidUuidAndSafeUnexpectedError() throws Exception {
    var id = UUID.randomUUID();
    when(service.detail(id)).thenThrow(new PaperService.PaperNotFound());
    mvc.perform(get("/api/v1/papers/" + id).header("Authorization", "Bearer valid"))
        .andExpect(status().isNotFound())
        .andExpect(jsonPath("$.error.message").value("Paper not found"));
    mvc.perform(get("/api/v1/papers/not-a-uuid").header("Authorization", "Bearer valid"))
        .andExpect(status().isUnprocessableEntity())
        .andExpect(jsonPath("$.detail[0].type").value("uuid_parsing"));
    doThrow(new IllegalArgumentException("password=secret query failed")).when(service).detail(id);
    mvc.perform(get("/api/v1/papers/" + id).header("Authorization", "Bearer valid"))
        .andExpect(status().isInternalServerError())
        .andExpect(jsonPath("$.error.code").value("INTERNAL_ERROR"))
        .andExpect(content().string(not(containsString("secret"))));
    doThrow(new IllegalStateException("password=secret SQL failed")).when(service).list(any());
    mvc.perform(get("/api/v1/papers").header("Authorization", "Bearer valid"))
        .andExpect(status().isInternalServerError())
        .andExpect(jsonPath("$.error.code").value("INTERNAL_ERROR"))
        .andExpect(content().string(not(containsString("secret"))));
  }

  @Test
  void authenticationAlsoAppliesWithAContextPath() throws Exception {
    mvc.perform(get("/java/api/v1/papers").contextPath("/java"))
        .andExpect(status().isUnauthorized());
    verifyNoInteractions(service);
    mvc.perform(
            get("/java/api/v1/papers").contextPath("/java").header("Authorization", "Bearer valid"))
        .andExpect(status().isOk());
    verify(service).list(any());
  }
}
