/** 模块职责：独立流程设置 API；管理员校验在服务层，读取无初始化副作用。 */
package com.mathagent.backend.api;

import com.mathagent.backend.application.ProcessPolicyService;
import java.util.List;
import java.util.Map;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PatchMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/api/v1/settings/process-policies")
public class ProcessPolicyController {
  private final ProcessPolicyService policies;

  public ProcessPolicyController(ProcessPolicyService policies) {
    this.policies = policies;
  }

  @GetMapping
  public List<ProcessPolicyDto> list() {
    return policies.list();
  }

  @GetMapping("/{purpose}")
  public ProcessPolicyDto get(@PathVariable String purpose) {
    return policies.get(purpose);
  }

  @PatchMapping("/{purpose}")
  public ProcessPolicyDto patch(
      @PathVariable String purpose, @RequestBody Map<String, Object> body) {
    return policies.patch(purpose, body);
  }
}
