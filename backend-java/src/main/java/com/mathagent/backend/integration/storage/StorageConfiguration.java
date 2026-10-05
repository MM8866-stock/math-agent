/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/storage/StorageConfiguration.java）。
 */
package com.mathagent.backend.integration.storage;

import java.nio.file.Path;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/** 把存储根绑定成单例读取器：根目录只在启动时读一次，运行期不接受请求参数覆盖。 */
@Configuration
public class StorageConfiguration {
  /** 存储根来自配置；隔离运行时由 JAVA_STORAGE_ROOT 指到专属卷。 */
  @Bean
  public AuthorizedAssetReader authorizedAssetReader(
      @Value("${mathagent.storage.root}") String root) {
    return new AuthorizedAssetReader(Path.of(root));
  }
}
