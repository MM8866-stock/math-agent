/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/outbound/ProviderTargetResolver.java）。
 */
package com.mathagent.backend.integration.outbound;

import java.net.InetAddress;
import java.net.UnknownHostException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/**
 * 公网提供方地址的解析与准入，对照 Python {@code resolve_target(public_url=...)}。
 *
 * <p>关键在「每一个答案都要过准入」：只校验第一个地址等于给多答案域名留了后门， 攻击者只要让其中一个答案指向内网即可。
 *
 * <p>DNS 超时按校验失败处理（Python 的 {@code _DnsTimeout} 同样翻成 {@code VALIDATION_ERROR}）——
 * 解析不出来就不放行，不做「超时就跳过校验」的降级。
 */
@Component
public class ProviderTargetResolver {
  private final Duration timeout;

  /** 读取解析超时；缺省与 Python 的总超时同量级。 */
  public ProviderTargetResolver(
      @Value("${mathagent.outbound.dns-timeout-seconds:10}") long timeoutSeconds) {
    this.timeout = Duration.ofSeconds(timeoutSeconds);
  }

  /** 解析并校验一个公网提供方地址；任一环节不合法都抛 {@link ProviderTargets.Rejected}。 */
  public ProviderTarget resolvePublic(String apiUrl) {
    String normalized = ProviderTargets.normalizePublicUrl(apiUrl);
    String hostname = hostOf(normalized);
    byte[] literal = ProviderTargets.parseLiteral(hostname);
    List<String> resolved = literal != null ? List.of() : resolveHost(hostname);
    if (literal == null && resolved.isEmpty()) throw new ProviderTargets.Rejected();
    List<String> validated = new ArrayList<>();
    if (literal != null) {
      validated.add(ProviderTargets.publicAddress(hostname));
    } else {
      // 去重保序：与 Python 的 dict.fromkeys 一致。
      for (String address : new LinkedHashSet<>(resolved)) {
        validated.add(ProviderTargets.publicAddress(address));
      }
    }
    return new ProviderTarget(
        normalized, hostname, ProviderTarget.PUBLIC_PORT, List.copyOf(validated));
  }

  /** 取规范化地址里的主机名；{@code normalizePublicUrl} 已保证有主机。 */
  private static String hostOf(String normalized) {
    int start = normalized.indexOf("://") + 3;
    int end = normalized.length();
    for (int index = start; index < normalized.length(); index++) {
      char c = normalized.charAt(index);
      if (c == '/' || c == ':') {
        end = index;
        break;
      }
    }
    String host = normalized.substring(start, end);
    return host.startsWith("[") ? host.substring(1, host.length() - 1) : host;
  }

  /**
   * 系统解析主机名；超时或解析失败都返回空表，由调用方按「解析不出」拒绝。
   *
   * <p>用独立线程加超时是因为 {@code InetAddress} 不带超时参数，而解析卡住不能变成请求卡住。
   */
  private List<String> resolveHost(String hostname) {
    ExecutorService executor =
        Executors.newSingleThreadExecutor(
            runnable -> {
              Thread thread = new Thread(runnable, "provider-target-dns");
              thread.setDaemon(true);
              return thread;
            });
    try {
      Callable<List<String>> task =
          () -> {
            try {
              List<String> addresses = new ArrayList<>();
              for (InetAddress address : InetAddress.getAllByName(hostname)) {
                addresses.add(ProviderTargets.canonical(address.getAddress()));
              }
              return addresses;
            } catch (UnknownHostException error) {
              // 解析不出来就是解析不出来，按空表交给调用方拒绝。
              return List.of();
            }
          };
      Future<List<String>> future = executor.submit(task);
      return future.get(timeout.toMillis(), TimeUnit.MILLISECONDS);
    } catch (InterruptedException error) {
      Thread.currentThread().interrupt();
      return List.of();
    } catch (ExecutionException | TimeoutException error) {
      return List.of();
    } finally {
      executor.shutdownNow();
    }
  }
}
