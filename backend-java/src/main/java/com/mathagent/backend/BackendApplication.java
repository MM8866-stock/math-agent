/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/BackendApplication.java）。 */
package com.mathagent.backend;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;

/** Spring Boot 启动类，负责装配整个 Java 后端应用上下文。 */
@SpringBootApplication
public class BackendApplication {
  /** 应用入口：把命令行参数原样交给 Spring Boot 启动内嵌容器。 */
  public static void main(String[] args) {
    SpringApplication.run(BackendApplication.class, args);
  }
}
