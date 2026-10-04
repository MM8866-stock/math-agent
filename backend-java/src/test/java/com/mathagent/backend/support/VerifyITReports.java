package com.mathagent.backend.support;

import java.nio.file.Files;
import java.nio.file.Path;
import javax.xml.XMLConstants;
import javax.xml.parsers.DocumentBuilderFactory;

/** Failsafe's verify accepts skipped tests; this additional gate deliberately does not. */
public final class VerifyITReports {
  private VerifyITReports() {}

  /** 命令行入口：参数为 IT 报告目录。 */
  public static void main(String[] args) throws Exception {
    verify(Path.of(args[0]));
  }

  /** 校验目录下所有 TEST-*.xml：必须有真实用例且零失败/错误/跳过，返回用例总数。 */
  public static int verify(Path directory) throws Exception {
    var factory = DocumentBuilderFactory.newInstance();
    factory.setFeature("http://apache.org/xml/features/disallow-doctype-decl", true);
    factory.setAttribute(XMLConstants.ACCESS_EXTERNAL_DTD, "");
    factory.setAttribute(XMLConstants.ACCESS_EXTERNAL_SCHEMA, "");
    int total = 0;
    try (var paths = Files.newDirectoryStream(directory, "TEST-*.xml")) {
      for (Path path : paths) {
        if (Files.isSymbolicLink(path) || Files.size(path) > 4 * 1024 * 1024) {
          throw new IllegalStateException("IT_REPORT_REFUSED");
        }
        var root = factory.newDocumentBuilder().parse(path.toFile()).getDocumentElement();
        int tests = Integer.parseInt(root.getAttribute("tests"));
        if (!root.getTagName().equals("testsuite")
            || tests <= 0
            || root.getElementsByTagName("testcase").getLength() != tests) {
          throw new IllegalStateException("IT_REPORT_REFUSED");
        }
        for (String key : new String[] {"failures", "errors", "skipped"}) {
          if (Integer.parseInt(root.getAttribute(key)) != 0) {
            throw new IllegalStateException("IT_REPORT_REFUSED");
          }
        }
        for (String key : new String[] {"failure", "error", "skipped"}) {
          if (root.getElementsByTagName(key).getLength() != 0) {
            throw new IllegalStateException("IT_REPORT_REFUSED");
          }
        }
        total = Math.addExact(total, tests);
      }
    }
    if (total <= 0) throw new IllegalStateException("IT_REPORT_REFUSED");
    return total;
  }
}
