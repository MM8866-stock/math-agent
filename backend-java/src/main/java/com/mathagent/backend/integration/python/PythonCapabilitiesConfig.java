/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/python/PythonCapabilitiesConfig.java）。
 */
package com.mathagent.backend.integration.python;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/** 只读 RPC 客户端 Bean；目标地址来自配置，默认回环明文端口与 Python 侧默认绑定一致。 */
@Configuration
public class PythonCapabilitiesConfig {
  /** 按配置的 RPC 目标地址创建客户端，容器关闭时自动释放通道。 */
  @Bean(destroyMethod = "close")
  PythonCapabilitiesClient pythonCapabilitiesClient(
      @Value("${mathagent.rpc.python-target}") String target) {
    return new PythonCapabilitiesClient(target);
  }
}
