package com.mathagent.backend.support;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;

import com.mathagent.backend.api.RuntimeIdentityController;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;

/** 隔离基础设施守卫：缺授权或非容器环境必须直接失败，IT 报告也不得含跳过或假计数。 */
class IsolatedInfrastructureTest {
  @TempDir Path temporary;

  @Test
  void missingAndHostGrantFailBeforeAnyConnection() {
    for (String path :
        new String[] {
          null, "", "/tmp/grant.json", "jdbc:postgresql://localhost:5432/questionbank"
        }) {
      assertThrows(IllegalStateException.class, () -> new IsolatedPostgres(path));
    }
    var context =
        new ApplicationContextRunner().withUserConfiguration(RuntimeIdentityController.class);
    context.run(value -> assertFalse(value.containsBean("runtimeIdentityController")));
    context
        .withPropertyValues("isolated.identity.enabled=false")
        .run(value -> assertFalse(value.containsBean("runtimeIdentityController")));
    context
        .withPropertyValues("isolated.identity.enabled=true")
        .run(value -> assertNotNull(value.getStartupFailure()));
  }

  @Test
  void reportRequiresRealCasesAndRejectsSkippedOrFalseCounters() throws Exception {
    assertThrows(IllegalStateException.class, () -> VerifyITReports.verify(temporary));
    Path report = temporary.resolve("TEST-example.xml");
    for (String content :
        new String[] {
          "<testsuite tests='0' failures='0' errors='0' skipped='0'/>",
          "<testsuite tests='1' failures='0' errors='0' skipped='1'><testcase><skipped/></testcase></testsuite>",
          "<testsuite tests='1' failures='0' errors='0' skipped='0'><testcase><failure/></testcase></testsuite>",
          "<testsuite tests='2' failures='0' errors='0' skipped='0'><testcase/></testsuite>"
        }) {
      Files.writeString(report, content);
      assertThrows(IllegalStateException.class, () -> VerifyITReports.verify(temporary));
    }
    Files.writeString(
        report, "<testsuite tests='1' failures='0' errors='0' skipped='0'><testcase/></testsuite>");
    assertEquals(1, VerifyITReports.verify(temporary));
  }
}
