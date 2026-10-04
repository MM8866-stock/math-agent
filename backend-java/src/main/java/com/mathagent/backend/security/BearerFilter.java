/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/security/BearerFilter.java）。
 */
package com.mathagent.backend.security;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.api.ErrorResponses;
import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.List;
import org.springframework.security.authentication.UsernamePasswordAuthenticationToken;
import org.springframework.security.core.authority.SimpleGrantedAuthority;
import org.springframework.security.core.context.SecurityContextHolder;
import org.springframework.web.filter.OncePerRequestFilter;

/** 在 MVC/JPA 之前完成鉴权；只注册进 SecurityFilterChain，不注册容器过滤器。 */
public final class BearerFilter extends OncePerRequestFilter {
  private final JwtIdentity identity;
  private final ObjectMapper mapper;

  /** 注入身份解析器与错误响应序列化器；本过滤器只处理业务只读路径。 */
  public BearerFilter(JwtIdentity identity, ObjectMapper mapper) {
    this.identity = identity;
    this.mapper = mapper;
  }

  @Override
  protected boolean shouldNotFilter(HttpServletRequest request) {
    // MockMvc 的 servletPath 可为空；使用去掉 context path 的实际请求路径。
    String path = request.getRequestURI().substring(request.getContextPath().length());
    for (String prefix :
        List.of(
            "/api/v1/papers",
            "/api/v1/imports",
            "/api/v1/questions",
            "/api/v1/reviews",
            "/api/v1/question-candidates",
            "/api/v1/settings")) {
      if (path.equals(prefix) || path.startsWith(prefix + "/")) return false;
    }
    return true;
  }

  @Override
  protected void doFilterInternal(
      HttpServletRequest request, HttpServletResponse response, FilterChain chain)
      throws ServletException, IOException {
    String header = request.getHeader("Authorization");
    if (header == null || !header.startsWith("Bearer ")) {
      ErrorResponses.write(
          response, mapper, 401, "INVALID_TOKEN", "Missing or malformed Authorization header");
      return;
    }
    String token = header.substring("Bearer ".length()).trim();
    if (token.isEmpty()) {
      ErrorResponses.write(response, mapper, 401, "INVALID_TOKEN", "Missing bearer token");
      return;
    }
    // 解析成功后写入 SecurityContext，角色以 ROLE_ 前缀暴露给 Spring Security。
    try {
      JwtIdentity.Identity principal = identity.read(token);
      var auth =
          new UsernamePasswordAuthenticationToken(
              principal,
              null,
              List.of(
                  new SimpleGrantedAuthority(
                      "ROLE_" + principal.role().toUpperCase(java.util.Locale.ROOT))));
      SecurityContextHolder.getContext().setAuthentication(auth);
      chain.doFilter(request, response);
    } catch (InvalidTokenException ex) {
      ErrorResponses.write(response, mapper, 401, "INVALID_TOKEN", ex.getMessage());
    } finally {
      SecurityContextHolder.clearContext();
    }
  }
}
