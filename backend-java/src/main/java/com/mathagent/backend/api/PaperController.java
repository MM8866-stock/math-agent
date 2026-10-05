/** 模块职责：Java 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/api/PaperController.java）。 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.PaperDeletionService;
import com.mathagent.backend.application.PaperEditService;
import com.mathagent.backend.application.PaperService;
import com.mathagent.backend.persistence.PaperFilters;
import jakarta.servlet.http.HttpServletRequest;
import java.math.BigInteger;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/** 试卷只读入口：健康检查、列表、详情、题目、处理历史与审计事件六个 GET。 */
@RestController
@RequestMapping("/api/v1")
public class PaperController {
  private final PaperService papers;
  private final PaperEditService paperEdits;
  private final PaperDeletionService paperDeletions;

  /** 注入试卷读服务、编辑服务与删除服务。 */
  public PaperController(
      PaperService papers, PaperEditService paperEdits, PaperDeletionService paperDeletions) {
    this.papers = papers;
    this.paperEdits = paperEdits;
    this.paperDeletions = paperDeletions;
  }

  /** 批量删除试卷：逐张独立提交，返回每张的结果；一张失败不影响其他。 */
  @PostMapping("/papers/batch-delete")
  public Map<String, Object> batchDelete(@RequestBody Map<String, Object> body) {
    Object raw = body.get("paper_ids");
    if (!(raw instanceof List<?> list)) {
      throw new RequestValidation(
          "list_type", "body", "paper_ids", "Input should be a valid list", raw, null);
    }
    List<UUID> ids = new ArrayList<>();
    for (Object item : list) ids.add(UuidParameter.parse(String.valueOf(item), "paper_ids"));
    List<Map<String, Object>> results = paperDeletions.deletePapers(ids);
    int deleted = 0;
    int failed = 0;
    for (Map<String, Object> item : results) {
      if ("deleted".equals(item.get("status"))) deleted++;
      else failed++;
    }
    Map<String, Object> response = new LinkedHashMap<>();
    response.put("deleted_count", deleted);
    response.put("failed_count", failed);
    response.put("results", results);
    return response;
  }

  /** 清理历史导入结果：只删非当前结果，返回各项计数合计。 */
  @DeleteMapping("/papers/{paper_id}/historical-results")
  public Map<String, Object> deleteHistoricalResults(@PathVariable("paper_id") String paperId) {
    return paperDeletions.deleteHistoricalResults(UuidParameter.parse(paperId, "paper_id"));
  }

  /** 健康检查：匿名可访问，固定返回 status=ok。 */
  @GetMapping("/health")
  public Map<String, String> health() {
    return Map.of("status", "ok");
  }

  /** 试卷列表：解析分页与筛选查询参数后交给服务层；页码无上界。 */
  @GetMapping("/papers")
  public PaperService.PageDto list(HttpServletRequest request) {
    BigInteger number = QueryParameters.page(QueryParameters.last(request, "page"));
    int size =
        QueryParameters.size("page_size", QueryParameters.last(request, "page_size"), 20, 100);
    String examYear = QueryParameters.last(request, "exam_year");
    Integer year = examYear == null ? null : QueryParameters.integer("exam_year", examYear);
    return papers.list(
        new PaperFilters(
            QueryParameters.last(request, "q"),
            QueryParameters.last(request, "subject"),
            QueryParameters.last(request, "grade"),
            year,
            QueryParameters.last(request, "region"),
            QueryParameters.last(request, "exam_type"),
            QueryParameters.last(request, "source"),
            number,
            size));
  }

  /** 试卷详情：不存在时抛 PaperNotFound，由 ApiErrors 映射为 404。 */
  /** 按乐观锁更新试卷元数据：先锁行、再校验版本，最后差量更新并审计。 */
  @PatchMapping("/papers/{paper_id}")
  public PaperDto patch(
      @PathVariable("paper_id") String paperId, @RequestBody Map<String, Object> body) {
    return paperEdits.update(UuidParameter.parse(paperId, "paper_id"), body);
  }

  @GetMapping("/papers/{paper_id}")
  public PaperDto detail(@PathVariable("paper_id") String paperId) {
    UUID id = UuidParameter.parse(paperId);
    // 查询层的 IllegalArgumentException 是内部错误，不是 UUID 输入错误。
    return papers.detail(id);
  }

  /** 试卷题目：按原卷顺序返回题目，题干已按原卷题号规范化。 */
  @GetMapping("/papers/{paper_id}/questions")
  public PaperDto.Questions questions(@PathVariable("paper_id") String paperId) {
    return papers.questions(UuidParameter.parse(paperId));
  }

  /** 处理历史：返回该试卷的导入任务列表，并标记当前结果指针。 */
  @GetMapping("/papers/{paper_id}/processing-history")
  public PaperDto.History processingHistory(@PathVariable("paper_id") String paperId) {
    return papers.processingHistory(UuidParameter.parse(paperId));
  }

  @GetMapping("/papers/{paper_id}/audit-events")
  /** 试卷审计事件：按时间倒序返回与该试卷关联的事件。 */
  public PaperDto.AuditEvents auditEvents(@PathVariable("paper_id") String paperId) {
    return papers.auditEvents(UuidParameter.parse(paperId));
  }
}
