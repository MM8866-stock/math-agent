/**
 * 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/security/SecurityConfig.java）。
 */
package com.mathagent.backend.security;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.api.ErrorResponses;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import javax.crypto.spec.SecretKeySpec;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.env.Environment;
import org.springframework.http.HttpMethod;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.oauth2.core.OAuth2TokenValidatorResult;
import org.springframework.security.oauth2.jose.jws.MacAlgorithm;
import org.springframework.security.oauth2.jwt.MappedJwtClaimSetConverter;
import org.springframework.security.oauth2.jwt.NimbusJwtDecoder;
import org.springframework.security.web.SecurityFilterChain;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;

/** Spring Security 装配：定义 JWT 解码器与唯一的安全过滤链。 */
@Configuration
public class SecurityConfig {
  /** 构建 JWT 身份解析器：先校验 JWT_SECRET 强度，再按 HS256 建解码器。 */
  @Bean
  JwtIdentity jwtIdentity(Environment environment) {
    String secret = environment.getProperty("JWT_SECRET");
    if (secret == null
        || secret.getBytes(StandardCharsets.UTF_8).length < 32
        || secret.isBlank()
        || secret.codePoints().distinct().count() == 1) {
      throw new IllegalStateException("JWT_SECRET must contain at least 32 UTF-8 bytes");
    }
    var key = new SecretKeySpec(secret.getBytes(StandardCharsets.UTF_8), "HmacSHA256");
    var decoder = NimbusJwtDecoder.withSecretKey(key).macAlgorithm(MacAlgorithm.HS256).build();
    var claimConverter = MappedJwtClaimSetConverter.withDefaults(Map.of());
    decoder.setClaimSetConverter(
        claims -> {
          var converted = claimConverter.convert(claims);
          // Python 签发的令牌不含 iat；不可拿转换器补出的 iat 做未来时间校验。
          if (!claims.containsKey("iat")) converted.remove("iat");
          return converted;
        });
    // 明确要求 exp 且零时钟宽限，nbf/iat 如有则核对；均在 JwtIdentity 完成。
    decoder.setJwtValidator(jwt -> OAuth2TokenValidatorResult.success());
    return new JwtIdentity(decoder);
  }

  /** 无状态安全链：仅 GET /api/v1/health 匿名，其余业务读要求已认证，写方法一律拒绝。 */
  @Bean
  SecurityFilterChain securityFilterChain(
      HttpSecurity http, JwtIdentity identity, ObjectMapper mapper) throws Exception {
    http.sessionManagement(s -> s.sessionCreationPolicy(SessionCreationPolicy.STATELESS))
        // 无状态 JWT API：浏览器表单场景的 CSRF 保护不适用，Python 侧同样没有 CSRF。
        .csrf(c -> c.disable())
        .requestCache(c -> c.disable())
        .formLogin(f -> f.disable())
        .httpBasic(b -> b.disable())
        .logout(l -> l.disable())
        .authorizeHttpRequests(
            a ->
                a.requestMatchers(HttpMethod.GET, "/api/v1/health")
                    .permitAll()
                    .requestMatchers(HttpMethod.GET, "/api/v1/papers", "/api/v1/papers/**")
                    .authenticated()
                    // 共享题库只读入口：普通 user 与 admin 都放行，可见性由查询层统一决定。
                    .requestMatchers(HttpMethod.GET, "/api/v1/questions", "/api/v1/questions/**")
                    .authenticated()
                    // 导入读取：单段与多段都要放行 —— S2-08 的逐题材料入口是
                    // /imports/{id}/bundles/{key}/pdf，只写 "/imports/*" 会落到 denyAll。
                    .requestMatchers(HttpMethod.GET, "/api/v1/imports", "/api/v1/imports/**")
                    .authenticated()
                    // 组卷网批次提交：非幂等写入口，入口只要求已认证，权限与幂等判定在 Python 侧。
                    .requestMatchers(HttpMethod.POST, "/api/v1/imports/zjw-batches")
                    .authenticated()
                    // 导入任务取消/重试：写入口，入口只要求已认证，权限与状态判定在 Python 侧。
                    .requestMatchers(
                        HttpMethod.POST,
                        "/api/v1/imports/*/cancel",
                        "/api/v1/imports/*/retry",
                        "/api/v1/imports/*/reprocess")
                    .authenticated()
                    // 导入任务删除：管理员入口，管理员判定在 Python 侧。
                    .requestMatchers(HttpMethod.DELETE, "/api/v1/imports/*")
                    .authenticated()
                    // 组卷网取消发现：同上，创建者/管理员判定在 Python 侧。
                    .requestMatchers(HttpMethod.POST, "/api/v1/imports/batches/*/cancel-discovery")
                    .authenticated()
                    // 批次执行控制：只要求已认证，创建者/管理员与状态闸门由 Python 服务判定。
                    .requestMatchers(
                        HttpMethod.POST,
                        "/api/v1/imports/batches/*/start",
                        "/api/v1/imports/batches/*/resume",
                        "/api/v1/imports/batches/*/cancel-execution",
                        "/api/v1/imports/batch-items/*/retry")
                    .authenticated()
                    // S2-03 版本化编辑：登录用户可 PATCH 单条试卷/题目，对象权限与乐观锁由服务层判定。
                    .requestMatchers(HttpMethod.PATCH, "/api/v1/papers/*", "/api/v1/questions/*")
                    .authenticated()
                    // S2-04 候选写路径：编辑用 PATCH，批准/重复关联/驳回用 POST；
                    // 对象权限、可见性与乐观锁由服务层按 review.py 的 candidate_for_mutation 判定。
                    .requestMatchers(HttpMethod.PATCH, "/api/v1/question-candidates/*")
                    .authenticated()
                    // S2-07 正式题删除：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.DELETE, "/api/v1/questions/*")
                    .authenticated()
                    .requestMatchers(HttpMethod.POST, "/api/v1/reviews/batch")
                    .authenticated()
                    // S2-07 试卷删除：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.POST, "/api/v1/papers/batch-delete")
                    .authenticated()
                    .requestMatchers(HttpMethod.DELETE, "/api/v1/papers/*/historical-results")
                    .authenticated()
                    .requestMatchers(
                        HttpMethod.POST,
                        "/api/v1/question-candidates/*/approve",
                        "/api/v1/question-candidates/*/link-duplicate",
                        "/api/v1/question-candidates/*/reject")
                    .authenticated()
                    // 审核读取：可见性由查询层按身份收窄，入口只要求已认证。
                    .requestMatchers(HttpMethod.GET, "/api/v1/reviews")
                    .authenticated()
                    .requestMatchers(HttpMethod.GET, "/api/v1/question-candidates/**")
                    .authenticated()
                    // 独立流程设置仅开放 GET/PATCH；服务层要求 admin，返回统一 PERMISSION_DENIED。
                    .requestMatchers(
                        HttpMethod.GET,
                        "/api/v1/settings/process-policies",
                        "/api/v1/settings/process-policies/*")
                    .authenticated()
                    .requestMatchers(HttpMethod.PATCH, "/api/v1/settings/process-policies/*")
                    .authenticated()
                    // 审核策略：入口只要求已认证，管理员判定在服务层，以便返回 PERMISSION_DENIED。
                    .requestMatchers(
                        "/api/v1/settings/review-policy", "/api/v1/settings/review-policy/**")
                    .authenticated()
                    // 模型提供方：入口只要求已认证，管理员判定在服务层，理由同上。
                    // 路径带 settings 前缀 —— settings router 的 prefix 是 /settings，不是裸 /model-providers。
                    .requestMatchers(HttpMethod.GET, "/api/v1/settings/model-providers")
                    .authenticated()
                    // 模型提供方删除：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.DELETE, "/api/v1/settings/model-providers/*")
                    .authenticated()
                    // 保存前模型发现：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(
                        HttpMethod.POST, "/api/v1/settings/model-providers/discover-models")
                    .authenticated()
                    // 模型发现：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.GET, "/api/v1/settings/model-providers/*/models")
                    .authenticated()
                    // 模型定价：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.PUT, "/api/v1/settings/model-prices/*")
                    .authenticated()
                    // 模型提供方更新：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.PATCH, "/api/v1/settings/model-providers/*")
                    .authenticated()
                    // 模型提供方连接测试：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.POST, "/api/v1/settings/model-providers/*/test")
                    .authenticated()
                    // 模型提供方探测：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.POST, "/api/v1/settings/model-providers/probe")
                    .authenticated()
                    // 模型提供方新建：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.POST, "/api/v1/settings/model-providers")
                    .authenticated()
                    // 模型提供方停用：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.POST, "/api/v1/settings/model-providers/*/disable")
                    .authenticated()
                    // 模型绑定删除：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.DELETE, "/api/v1/settings/model-bindings/*")
                    .authenticated()
                    // 模型绑定草稿：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(
                        HttpMethod.POST,
                        "/api/v1/settings/model-bindings/question-split/drafts",
                        "/api/v1/settings/model-bindings/*/drafts")
                    .authenticated()
                    // 模型绑定启停：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(
                        HttpMethod.POST,
                        "/api/v1/settings/model-bindings/*/deactivate",
                        "/api/v1/settings/model-bindings/*/reactivate")
                    .authenticated()
                    // 模型绑定启用：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.POST, "/api/v1/settings/model-bindings/*/activate")
                    .authenticated()
                    // 模型绑定：同样只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.GET, "/api/v1/settings/model-bindings")
                    .authenticated()
                    // 模型用量：入口只要求已认证，管理员判定在服务层。
                    .requestMatchers(HttpMethod.GET, "/api/v1/settings/model-usage/**")
                    .authenticated()
                    .anyRequest()
                    .denyAll())
        .exceptionHandling(
            e ->
                e.authenticationEntryPoint(
                        (req, res, ex) ->
                            ErrorResponses.write(
                                res,
                                mapper,
                                401,
                                "INVALID_TOKEN",
                                "Missing or malformed Authorization header"))
                    .accessDeniedHandler(
                        (req, res, ex) ->
                            ErrorResponses.write(
                                res, mapper, 403, "ACCESS_DENIED", "Access denied")))
        .addFilterBefore(
            new BearerFilter(identity, mapper), UsernamePasswordAuthenticationFilter.class);
    return http.build();
  }
}
