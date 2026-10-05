/**
 * 模块职责：Java
 * 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/security/SecurityChainTest.java）。
 */
package com.mathagent.backend.security;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

import com.mathagent.backend.api.PaperController;
import com.mathagent.backend.application.PaperDeletionService;
import com.mathagent.backend.application.PaperEditService;
import com.mathagent.backend.application.PaperService;
import com.nimbusds.jose.jwk.source.ImmutableSecret;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import javax.crypto.spec.SecretKeySpec;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest;
import org.springframework.boot.test.mock.mockito.MockBean;
import org.springframework.context.annotation.Import;
import org.springframework.security.oauth2.jose.jws.MacAlgorithm;
import org.springframework.security.oauth2.jwt.JwsHeader;
import org.springframework.security.oauth2.jwt.JwtClaimsSet;
import org.springframework.security.oauth2.jwt.JwtEncoderParameters;
import org.springframework.security.oauth2.jwt.NimbusJwtEncoder;
import org.springframework.security.test.web.servlet.request.SecurityMockMvcRequestPostProcessors;
import org.springframework.test.context.TestPropertySource;
import org.springframework.test.web.servlet.MockMvc;

/** MVC slice 跑真正 SecurityFilterChain，不启动 JPA 或数据库。 */
@WebMvcTest(PaperController.class)
@Import(SecurityConfig.class)
@TestPropertySource(properties = "JWT_SECRET=test-only-key-with-more-than-32-bytes-123")
class SecurityChainTest {
  @Autowired MockMvc mvc;
  @MockBean PaperService service;
  @MockBean PaperEditService editService;
  @MockBean PaperDeletionService paperDeletionService;

  /** 用测试密钥签发合法 HS256 令牌。 */
  private String token() {
    var key =
        new SecretKeySpec(
            "test-only-key-with-more-than-32-bytes-123".getBytes(StandardCharsets.UTF_8),
            "HmacSHA256");
    var claims =
        JwtClaimsSet.builder()
            .claim("user_id", UUID.randomUUID().toString())
            .expiresAt(Instant.now().plusSeconds(300))
            .build();
    return new NimbusJwtEncoder(new ImmutableSecret<>(key))
        .encode(JwtEncoderParameters.from(JwsHeader.with(MacAlgorithm.HS256).build(), claims))
        .getTokenValue();
  }

  @Test
  void onlyHealthAnonymousPapersAuthenticatedAndWriteDenied() throws Exception {
    mvc.perform(get("/api/v1/health")).andExpect(status().isOk());
    mvc.perform(get("/api/v1/papers")).andExpect(status().isUnauthorized());
    when(service.list(any())).thenReturn(new PaperService.PageDto(List.of(), 0, 1, 20));
    String bearer = "Bearer " + token();
    mvc.perform(get("/api/v1/papers").header("Authorization", bearer)).andExpect(status().isOk());
    mvc.perform(
            post("/api/v1/papers")
                .with(SecurityMockMvcRequestPostProcessors.csrf())
                .header("Authorization", bearer))
        .andExpect(status().isForbidden());
  }
}
