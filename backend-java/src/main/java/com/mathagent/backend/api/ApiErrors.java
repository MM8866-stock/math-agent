/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/ApiErrors.java）。 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.PaperService;
import com.mathagent.backend.application.QuestionQueryService;
import com.mathagent.backend.integration.python.RpcFailure;
import com.mathagent.backend.security.InvalidTokenException;
import java.util.Map;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

/** 全局异常映射：把应用异常统一翻译为与 Python 入口一致的错误响应。 */
@RestControllerAdvice
public class ApiErrors {
  /** 试卷不存在：返回 404 RESOURCE_NOT_FOUND。 */
  @ExceptionHandler(PaperService.PaperNotFound.class)
  ResponseEntity<Map<String, Object>> notFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Paper not found", null));
  }

  /** 题目读入口的 404：与 Python question_or_404 的消息逐字一致。 */
  @ExceptionHandler(QuestionQueryService.QuestionNotFound.class)
  ResponseEntity<Map<String, Object>> questionNotFound() {
    return ResponseEntity.status(HttpStatus.NOT_FOUND)
        .body(ErrorResponses.body("RESOURCE_NOT_FOUND", "Question not found", null));
  }

  /** RPC 已映射好的 HTTP 失败：状态/正文/关联 ID 原样写出，不再二次包装。 */
  @ExceptionHandler(RpcFailure.class)
  ResponseEntity<Map<String, Object>> rpcFailure(RpcFailure ex) {
    return ResponseEntity.status(ex.httpStatus()).body(ex.body());
  }

  /** Bearer 在入口无法成立：与既有 401 形状一致，消息只来自已审定静态文本。 */
  @ExceptionHandler(InvalidTokenException.class)
  ResponseEntity<Map<String, Object>> invalidToken(InvalidTokenException ex) {
    return ResponseEntity.status(HttpStatus.UNAUTHORIZED)
        .body(ErrorResponses.body("INVALID_TOKEN", ex.getMessage(), null));
  }

  // FastAPI 的参数解析错误不是 BusinessError：保持原生 {detail:[...]} 形式。
  @ExceptionHandler(RequestValidation.class)
  ResponseEntity<Map<String, Object>> validation(RequestValidation ex) {
    return ResponseEntity.unprocessableEntity().body(Map.of("detail", ex.detail()));
  }

  /** 兜底处理：任何未单独映射的异常都返回不泄露内部细节的 500。 */
  @ExceptionHandler(Exception.class)
  ResponseEntity<Map<String, Object>> unexpected(Exception ex) {
    // 不在响应或日志中写入异常消息、SQL、连接串或请求头。
    return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR)
        .body(ErrorResponses.body("INTERNAL_ERROR", "Internal server error", null));
  }
}
