#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Mem0 快速搜索工具

用法：
    python scripts/mem0_quick_search.py "FastAPI"
    python scripts/mem0_quick_search.py "设计原则"
"""

import sys
import os

# 添加项目根目录到 Python 路径
project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, project_root)

from scripts.mem0_manager import MathAgentMemoryManager

def quick_search(query: str, limit: int = 5):
    """快速搜索记忆"""
    manager = MathAgentMemoryManager()

    print(f"搜索: '{query}'")
    print("=" * 60)

    results = manager.search(query, limit=limit)

    if not results:
        print("未找到相关记忆")
        return

    for i, result in enumerate(results, 1):
        memory = result['memory']
        metadata = result.get('metadata', {})

        # 解析记忆类型
        mem_type = metadata.get('category', 'unknown')
        type_labels = {
            'user_preference': '[用户偏好]',
            'design_principle': '[设计原则]',
            'lesson': '[踩坑教训]',
            'decision': '[重大决策]'
        }
        label = type_labels.get(mem_type, f'[{mem_type}]')

        print(f"\n{i}. {label}")
        print(f"   {memory}")

        # 显示创建时间
        created_at = metadata.get('created_at', '')
        if created_at:
            print(f"   时间: {created_at[:10]}")

    print("\n" + "=" * 60)
    print(f"找到 {len(results)} 条相关记忆")

def show_stats():
    """显示记忆统计"""
    manager = MathAgentMemoryManager()

    print("=" * 60)
    print("MathAgent 记忆系统统计")
    print("=" * 60)

    all_memories = manager.get_all_memories()

    # 按类型统计
    stats = {}
    for mem in all_memories:
        category = mem.get('metadata', {}).get('category', 'unknown')
        stats[category] = stats.get(category, 0) + 1

    type_labels = {
        'user_preference': '用户偏好',
        'design_principle': '设计原则',
        'lesson': '踩坑教训',
        'decision': '重大决策'
    }

    print(f"\n总记忆数: {len(all_memories)}")
    print("\n分类统计:")
    for category, count in sorted(stats.items()):
        label = type_labels.get(category, category)
        print(f"  {label}: {count} 条")

    print("\n" + "=" * 60)

if __name__ == "__main__":
    # 设置 stdout 编码为 utf-8
    if sys.platform == 'win32':
        import io
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')

    if len(sys.argv) < 2:
        print("用法: python mem0_quick_search.py <查询关键词>")
        print("      python mem0_quick_search.py --stats")
        print("\n示例:")
        print("  python mem0_quick_search.py 'FastAPI'")
        print("  python mem0_quick_search.py '设计原则'")
        print("  python mem0_quick_search.py --stats")
        sys.exit(1)

    if sys.argv[1] == "--stats":
        show_stats()
    else:
        query = sys.argv[1]
        limit = int(sys.argv[2]) if len(sys.argv) > 2 else 5
        quick_search(query, limit)
