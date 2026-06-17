"""
Mem0 记忆管理器 - MathAgent 项目跨会话记忆系统

功能：
1. 用户偏好管理
2. 设计原则记忆
3. 踩坑教训记录
4. 项目决策历史
5. 技术债务追踪

注意：完全本地化实现，无任何外部API调用
"""

import os
import json
from typing import List, Dict, Any, Optional
from datetime import datetime


class MathAgentMemoryManager:
    """MathAgent 项目记忆管理器"""

    def __init__(self, user_id: str = "math_agent_user"):
        """
        初始化记忆管理器（完全本地，无外部API调用）

        Args:
            user_id: 用户ID（默认为项目级别）
        """
        self.user_id = user_id

        # 记忆文件放在项目根目录
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.memory_file = os.path.join(project_root, "mem0_storage.json")
        self.memories = self._load_memories()
        print("✅ Mem0 初始化成功（本地文件模式，无外部API调用）")

    def _load_memories(self) -> List[Dict[str, Any]]:
        """从本地文件加载记忆"""
        if os.path.exists(self.memory_file):
            import json
            try:
                with open(self.memory_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception as e:
                print(f"⚠️ 加载记忆失败: {e}，使用空记忆")
                return []
        return []

    def _save_memories(self) -> None:
        """保存记忆到本地文件"""
        import json
        with open(self.memory_file, 'w', encoding='utf-8') as f:
            json.dump(self.memories, f, ensure_ascii=False, indent=2)

    def _add_memory(self, message: str, metadata: Dict[str, Any]) -> None:
        """添加记忆（内部方法）"""
        memory = {
            "id": len(self.memories) + 1,
            "user_id": self.user_id,
            "memory": message,
            "metadata": metadata
        }
        self.memories.append(memory)
        self._save_memories()

    def add_user_preference(self, preference: str, category: str = "general") -> None:
        """
        添加用户偏好

        Args:
            preference: 偏好描述
            category: 分类（general/coding/documentation/workflow）
        """
        message = f"[用户偏好-{category}] {preference}"
        self._add_memory(message, metadata={
            "type": "user_preference",
            "category": category,
            "created_at": datetime.now().isoformat()
        })
        print(f"✅ 已记录用户偏好: {preference}")

    def add_design_principle(self, principle: str, reason: str, case: Optional[str] = None) -> None:
        """
        添加设计原则

        Args:
            principle: 设计原则
            reason: 原因
            case: 典型案例（可选）
        """
        message = f"[设计原则] {principle}\n原因: {reason}"
        if case:
            message += f"\n案例: {case}"

        self._add_memory(message, metadata={
            "type": "design_principle",
            "principle": principle,
            "created_at": datetime.now().isoformat()
        })
        print(f"✅ 已记录设计原则: {principle}")

    def add_lesson_learned(self, mistake: str, correction: str, why: str) -> None:
        """
        添加踩坑教训

        Args:
            mistake: 错误做法
            correction: 正确做法
            why: 为什么错了
        """
        message = f"[教训] ❌ 错误: {mistake}\n✅ 正确: {correction}\n💡 原因: {why}"

        self._add_memory(message, metadata={
            "type": "lesson",
            "created_at": datetime.now().isoformat()
        })
        print(f"✅ 已记录教训: {mistake[:50]}...")

    def add_decision(self, decision: str, context: str, alternatives: List[str], reason: str) -> None:
        """
        添加重大决策

        Args:
            decision: 决策内容
            context: 背景
            alternatives: 备选方案
            reason: 选择理由
        """
        alt_str = "\n".join([f"  - {alt}" for alt in alternatives])
        message = f"""[决策] {decision}
背景: {context}
备选方案:
{alt_str}
选择理由: {reason}
"""
        self._add_memory(message, metadata={
            "type": "decision",
            "decision": decision,
            "created_at": datetime.now().isoformat()
        })
        print(f"✅ 已记录决策: {decision}")

    def search(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """
        搜索记忆（简单关键词匹配）

        Args:
            query: 查询内容
            limit: 返回数量

        Returns:
            相关记忆列表
        """
        results = []
        query_lower = query.lower()

        for mem in self.memories:
            memory_text = mem.get('memory', '').lower()
            if query_lower in memory_text:
                results.append(mem)

        return results[:limit]

    def get_all_memories(self) -> List[Dict[str, Any]]:
        """
        获取所有记忆

        Returns:
            所有记忆列表
        """
        return self.memories

    def export_to_markdown(self, output_path: str) -> None:
        """
        导出记忆到 Markdown 文件

        Args:
            output_path: 输出文件路径
        """
        memories = self.get_all_memories()

        with open(output_path, 'w', encoding='utf-8') as f:
            f.write("# MathAgent 项目记忆导出\n\n")
            f.write(f"**导出时间**: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n")
            f.write(f"**记忆总数**: {len(memories)}\n\n")
            f.write("---\n\n")

            # 按类型分组
            by_type = {}
            for mem in memories:
                mem_type = mem.get('metadata', {}).get('type', 'unknown')
                if mem_type not in by_type:
                    by_type[mem_type] = []
                by_type[mem_type].append(mem)

            # 输出各类型
            type_names = {
                'user_preference': '用户偏好',
                'design_principle': '设计原则',
                'lesson': '踩坑教训',
                'decision': '重大决策',
                'unknown': '其他'
            }

            for mem_type, type_name in type_names.items():
                if mem_type in by_type:
                    f.write(f"## {type_name}\n\n")
                    for mem in by_type[mem_type]:
                        created = mem.get('metadata', {}).get('created_at', 'N/A')
                        memory_text = mem.get('memory', 'N/A')
                        f.write(f"### {created}\n\n")
                        f.write(f"{memory_text}\n\n")
                        f.write("---\n\n")

        print(f"✅ 记忆已导出到: {output_path}")


def initialize_project_memories():
    """初始化 MathAgent 项目的核心记忆"""

    manager = MathAgentMemoryManager()

    # 用户偏好
    manager.add_user_preference(
        "专注于高中数学题库和AI解题系统，不涉及金融领域",
        category="general"
    )
    manager.add_user_preference(
        "文档必须使用中文，技术术语保持英文",
        category="documentation"
    )
    manager.add_user_preference(
        "项目结构清晰，前后端分离，backend使用FastAPI",
        category="coding"
    )

    # 设计原则
    manager.add_design_principle(
        principle="题目解析需要分步骤展示思路",
        reason="帮助学生理解解题过程，不只是给出答案",
        case="数学题解需要显示: 分析 → 解题步骤 → 答案"
    )

    manager.add_design_principle(
        principle="LLM分析流水线架构",
        reason="题目解析、知识点提取、难度评估需要模块化处理",
        case="题库MVP使用流水线方案: 题目识别 → 知识点标注 → 难度分级"
    )

    # 重大决策
    manager.add_decision(
        decision="使用FastAPI作为后端框架",
        context="需要快速构建RESTful API，支持异步处理",
        alternatives=[
            "Django - 功能全面但较重",
            "FastAPI - 现代、快速、类型提示（采用）",
            "Flask - 轻量但功能较少"
        ],
        reason="FastAPI提供自动API文档、类型检查、异步支持，适合AI应用"
    )

    print("\n✅ MathAgent 项目核心记忆初始化完成")
    print("\n📊 记忆统计:")
    all_memories = manager.get_all_memories()
    print(f"  - 总记忆数: {len(all_memories)}")

    # 导出到文件
    os.makedirs("docs", exist_ok=True)
    manager.export_to_markdown("docs/mem0_export.md")

    return manager


if __name__ == "__main__":
    import sys
    # 设置 stdout 编码为 utf-8
    if sys.platform == 'win32':
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

    print("初始化 MathAgent Mem0 记忆系统...\n")
    manager = initialize_project_memories()

    print("\n" + "="*60)
    print("使用示例:")
    print("="*60)

    # 搜索示例
    print("\n搜索: 'FastAPI'")
    results = manager.search("FastAPI", limit=3)
    for i, result in enumerate(results, 1):
        print(f"\n{i}. {result.get('memory', 'N/A')[:100]}...")

    print("\n搜索: '设计原则'")
    results = manager.search("设计原则", limit=2)
    for i, result in enumerate(results, 1):
        print(f"\n{i}. {result.get('memory', 'N/A')[:100]}...")
