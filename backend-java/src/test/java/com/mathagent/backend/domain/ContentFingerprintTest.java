/**
 * 模块职责：Java
 * 后端自动化测试（backend-java/src/test/java/com/mathagent/backend/domain/ContentFingerprintTest.java）。
 */
package com.mathagent.backend.domain;

import static org.junit.jupiter.api.Assertions.assertEquals;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.util.List;
import org.junit.jupiter.api.Test;

/**
 * 内容指纹与 Python 的逐字节一致性。
 *
 * <p>期望值由后端 venv 直接调用 {@code app.services.questions.fingerprint.question_fingerprint} 生成
 * （输入见每例的入参），不是手算或从 Java 实现反推。指纹出现在题目详情响应里，属于对外契约。
 */
class ContentFingerprintTest {
  private static final ObjectMapper JSON = new ObjectMapper();

  /** 题目在数据库里的 question_type 文本；Python 侧对应 QuestionType 枚举成员。 */
  private static final String CHOICE = "choice";

  private static final String SUBJECTIVE = "subjective";
  private static final String PROOF = "proof";
  private static final String FILL_BLANK = "fill_blank";
  private static final String UNKNOWN = "unknown";

  @Test
  void matchesPythonForStemOptionsAndFormulas() {
    assertEquals(
        "a9fb319f2fcb98c1845762fac3e307b63ee797a315f23c0b3f14cee418c1ddf8",
        ContentFingerprint.of(CHOICE, "3. 计算 $1+1$ 的值", json("[\"A. 1\",\"B. 2\"]"), null));
    assertEquals(
        "eea2497e047e868d45c51426dacd2e2d3f4bddef96f1af12e5c1d096c9842620",
        ContentFingerprint.of(CHOICE, "3. 计算 $1+1$ 的值", null, null));
    assertEquals(
        "f31acff57b25cf22a23db15b1b6ba76eeb66cfaa3eefa1d27a42fb3e483fe7b4",
        ContentFingerprint.of(SUBJECTIVE, "证明：三角形内角和为180度", null, null));
    assertEquals(
        "54180a65bfa2078860458a1a63e4e5fc484260c8364bcb94cc6f7409494c535e",
        ContentFingerprint.of(
            SUBJECTIVE, "已知函数 $f(x)=x^2$，求 $f(2)$。", null, json("[\"x^2\",\"f(2)\"]")));
    assertEquals(
        "256ffaaea630d5775c1104580f1e4f5a9ff6b2e03dd3206e832746a7ae17c3ce",
        ContentFingerprint.of(UNKNOWN, "设 $a$ 为实数，求 $a+1$。\n\n【答案】2", null, null));
    assertEquals(
        "cd2141045b28f2b0378562453dcb2074b39020f9ef747c838734841d2d3e0709",
        ContentFingerprint.of(UNKNOWN, "3. 已知 $x$ 满足 $x^2=4$，则 $x=$____", null, null));
    assertEquals(
        "973d5b222d954f887a330c0df1dac9fa256b6c212cf9559fd238d662c863e3ea",
        ContentFingerprint.of(
            FILL_BLANK, "填空：$\\frac{1}{2}$ 的值", json("{\"B\":\"2\",\"A\":\"1\"}"), null));
    assertEquals(
        "07962c8d1830a7f1c1b3ebce381ae29a1a1038893876dcf694c2b0910b35f6bc",
        ContentFingerprint.of(PROOF, "  　 证明：$a+b=b+a$ ", json("[]"), json("[]")));
  }

  @Test
  void matchesPythonForTheStage2EditFixtureQuestions() {
    assertEquals(
        "0d67a53cf9194cec39e343dc9526499eee7c0929e1dd802071325a178c62c89e",
        ContentFingerprint.of(SUBJECTIVE, "3. 已知 a、b 为实数，求 a+b 的值。", null, null));
    assertEquals(
        "54e60de8597189ce3c676524cdfa0e43348710a8ad8a69b0ead0dfbfe72f9cc5",
        ContentFingerprint.of(SUBJECTIVE, "已知 a、b 为实数，求 a+b 与 a-b 的值。", null, null));
    assertEquals(
        "a0c31b2ae209236a265a9119c055c8f5d156f66406b4cf0d5f1b692e82578d95",
        ContentFingerprint.of(SUBJECTIVE, "13、求 1+1 的值。", null, null));
    assertEquals(
        "4cbf6dfd7324b2d7dea90e5e7ced247341980e550c2b86105b8e6125bd736bff",
        ContentFingerprint.of(SUBJECTIVE, "15、已知 a、b 为实数，求 a-b 的值。", null, null));
  }

  /**
   * Python 传给 {@code question_fingerprint} 的是 {@code QuestionType} 枚举成员，而 {@code
   * str(QuestionType.choice)} 是 {@code "QuestionType.choice"} ——
   * 永远匹配不上别名表，因此题型一律由选项与题干推断，存储的题型不参与判定。
   */
  @Test
  void infersQuestionTypeFromOptionsAndStemRatherThanStoredType() {
    assertEquals(
        "choice",
        ContentFingerprint.normalize(CHOICE, "计算 1+1", json("[\"A. 1\"]"), null).questionType());
    assertEquals(
        "unknown", ContentFingerprint.normalize(CHOICE, "计算 1+1", null, null).questionType());
    assertEquals(
        "proof", ContentFingerprint.normalize(PROOF, "证明：a+b=b+a", null, null).questionType());
    assertEquals(
        "fill_blank",
        ContentFingerprint.normalize(FILL_BLANK, "求 $x=$____", null, null).questionType());
  }

  /** 答案区被截断后公式改为从题面重新提取，不再使用请求里的 formulas。 */
  @Test
  void dropsProvidedFormulasWhenStemHasAnAnswerSection() {
    ContentFingerprint.Normalized normalized =
        ContentFingerprint.normalize(
            UNKNOWN, "求 $a$ 的值。\n\n【答案】$b$", null, json("[\"should-not-appear\"]"));
    assertEquals(List.of("a"), normalized.formulas());
    assertEquals("求 $a$ 的值。", normalized.stem());
  }

  /** options_json 是字符串时按选项标记切分，不是当成单个选项。 */
  @Test
  void splitsStringOptionsOnOptionMarkers() {
    assertEquals(
        "dee79a57442795c6026e2e025f08587acbbf3b8b462e10c0d1c7363e7869220c",
        ContentFingerprint.of(UNKNOWN, "求值。", json("\"A. 1 B. 2\""), null));
    assertEquals(
        List.of("1", "2"),
        ContentFingerprint.normalize(UNKNOWN, "求值。", json("\"A. 1 B. 2\""), null).options());
    assertEquals(
        List.of(), ContentFingerprint.normalize(UNKNOWN, "求值。", json("\"1;2;3\""), null).options());
  }

  /** 题面两端是 NBSP 等 Java 不认的空白时，仍按 Python 的 isspace 集合去除。 */
  @Test
  void stripsPythonWhitespaceIncludingNbsp() {
    assertEquals("求值。", ContentFingerprint.normalize(UNKNOWN, " 求值。 ", null, null).stem());
    assertEquals("x", ContentFingerprint.stripPython(" x "));
    assertEquals("", ContentFingerprint.stripPython(" "));
  }

  private static JsonNode json(String value) {
    try {
      return JSON.readTree(value);
    } catch (Exception error) {
      throw new IllegalStateException(error);
    }
  }
}
