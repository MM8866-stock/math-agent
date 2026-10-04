/**
 * 模块职责：Java
 * 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/architecture/LayerBoundaryTest.java）。
 */
package com.mathagent.backend.architecture;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.mathagent.backend.persistence.PaperEntity;
import java.lang.reflect.Method;
import java.lang.reflect.ParameterizedType;
import java.lang.reflect.Type;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/** 架构边界守卫：api 包不得出现通用 RPC 代理或透传，控制器也不得返回 JPA 实体。 */
class LayerBoundaryTest {
  @Test
  void apiHasNoGenericRpcProxyAndDoesNotReturnEntities() throws Exception {
    Path api = modulePath("src/main/java/com/mathagent/backend/api");
    try (Stream<Path> files = Files.list(api)) {
      for (Path file : files.filter(path -> path.toString().endsWith(".java")).toList()) {
        String name = file.getFileName().toString();
        String source = Files.readString(file);
        assertFalse(name.endsWith("Proxy.java"), name);
        assertFalse(source.contains("io.grpc"), name);
        assertFalse(source.contains("WebClient"), name);
        assertFalse(source.contains("RestClient"), name);
        assertFalse(source.contains("RestTemplate"), name);
        assertFalse(source.contains("RpcProxy"), name);
        assertFalse(source.contains("\"/**\""), name);
        if (source.lines().anyMatch(line -> line.strip().equals("@RestController"))) {
          Class<?> controller =
              Class.forName("com.mathagent.backend.api." + name.replace(".java", ""));
          assertTrue(controller.isAnnotationPresent(RestController.class), name);
          for (Method method : controller.getDeclaredMethods()) {
            if (isMapping(method)) {
              assertFalse(
                  mentions(method.getGenericReturnType(), PaperEntity.class), method.toString());
            }
          }
        }
      }
    }
    assertFalse(PaperEntity.class.isAnnotationPresent(RestController.class));
  }

  private static boolean isMapping(Method method) {
    return method.isAnnotationPresent(RequestMapping.class)
        || method.isAnnotationPresent(GetMapping.class)
        || method.isAnnotationPresent(PostMapping.class)
        || method.isAnnotationPresent(PutMapping.class)
        || method.isAnnotationPresent(PatchMapping.class)
        || method.isAnnotationPresent(DeleteMapping.class);
  }

  private static boolean mentions(Type type, Class<?> banned) {
    if (type instanceof Class<?> raw) return banned.isAssignableFrom(raw);
    if (type instanceof ParameterizedType parameterized) {
      if (mentions(parameterized.getRawType(), banned)) return true;
      for (Type argument : parameterized.getActualTypeArguments()) {
        if (mentions(argument, banned)) return true;
      }
    }
    return false;
  }

  private static Path modulePath(String relative) {
    Path direct = Path.of(relative);
    if (Files.isDirectory(direct)) return direct;
    Path nested = Path.of("backend-java").resolve(relative);
    assertTrue(Files.isDirectory(nested), relative);
    return nested;
  }
}
