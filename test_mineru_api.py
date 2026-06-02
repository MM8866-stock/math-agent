"""
MinerU API 测试脚本 - 上传本地 PDF 文件并解析
流程：
1. 调用 /api/v4/file-urls/batch 获取上传链接
2. PUT 上传文件到返回的 URL
3. 通过 batch_id 轮询解析结果
"""
import requests
import time
import json
import os

# ========== 配置 ==========
TOKEN = "eyJ0eXBlIjoiSldUIiwiYWxnIjoiSFM1MTIifQ.eyJqdGkiOiIzMTQwMDYxNSIsInJvbCI6IlJPTEVfUkVHSVNURVIiLCJpc3MiOiJPcGVuWExhYiIsImlhdCI6MTc4MDA3MTcxNiwiY2xpZW50SWQiOiJsa3pkeDU3bnZ5MjJqa3BxOXgydyIsInBob25lIjoiIiwib3BlbklkIjpudWxsLCJ1dWlkIjoiMGFhZjhhODktNTJiYi00ZDc4LTk1ZGUtODFmNDM5YjJhYWNkIiwiZW1haWwiOiIiLCJleHAiOjE3ODc4NDc3MTZ9.W-TaAgdA32FYg-uvnEqsau8qPwWn0LRZXykxZdzG3R-YsOR8fkOu2COtWFUyqxDoFpceFrxHk97tiBTZw9_GNQ"
FILE_PATH = r"c:\Users\Meng\Documents\CodexProject\math-agent\空间向量运算(学生版).pdf"
BASE_URL = "https://mineru.net"
MODEL_VERSION = "vlm"  # pipeline / vlm / MinerU-HTML
POLL_INTERVAL = 10  # 轮询间隔（秒）
MAX_POLL = 60  # 最大轮询次数

HEADERS = {
    "Content-Type": "application/json",
    "Authorization": f"Bearer {TOKEN}"
}


def step1_get_upload_url():
    """步骤1: 获取文件上传链接"""
    print("=" * 60)
    print("步骤1: 获取文件上传链接")
    print("=" * 60)

    file_name = os.path.basename(FILE_PATH)
    url = f"{BASE_URL}/api/v4/file-urls/batch"
    data = {
        "files": [
            {"name": file_name, "is_ocr": True}
        ],
        "model_version": MODEL_VERSION
    }

    print(f"请求 URL: {url}")
    print(f"请求体: {json.dumps(data, ensure_ascii=False, indent=2)}")

    res = requests.post(url, headers=HEADERS, json=data)
    print(f"状态码: {res.status_code}")
    result = res.json()
    print(f"响应: {json.dumps(result, ensure_ascii=False, indent=2)}")

    if res.status_code == 200 and result.get("code") == 0:
        batch_id = result["data"]["batch_id"]
        file_urls = result["data"]["file_urls"]
        print(f"\n✅ 成功! batch_id={batch_id}")
        print(f"上传链接: {file_urls}")
        return batch_id, file_urls
    else:
        print(f"\n❌ 获取上传链接失败: {result.get('msg')}")
        return None, None


def step2_upload_file(file_urls):
    """步骤2: 上传文件到返回的 URL"""
    print("\n" + "=" * 60)
    print("步骤2: 上传文件")
    print("=" * 60)

    file_size = os.path.getsize(FILE_PATH)
    print(f"文件: {FILE_PATH}")
    print(f"文件大小: {file_size / 1024:.1f} KB")

    upload_url = file_urls[0]
    print(f"上传到: {upload_url}")

    with open(FILE_PATH, 'rb') as f:
        # 注意：上传时不设置 Content-Type
        res = requests.put(upload_url, data=f)

    print(f"上传状态码: {res.status_code}")
    if res.status_code == 200:
        print("✅ 文件上传成功!")
        return True
    else:
        print(f"❌ 文件上传失败: {res.status_code}")
        print(f"响应: {res.text[:500]}")
        return False


def step3_poll_result(batch_id):
    """步骤3: 轮询解析结果"""
    print("\n" + "=" * 60)
    print("步骤3: 轮询解析结果")
    print("=" * 60)

    url = f"{BASE_URL}/api/v4/extract-results/batch/{batch_id}"
    # 批量查询用的 header 不需要 Content-Type
    poll_headers = {
        "Authorization": f"Bearer {TOKEN}"
    }

    print(f"查询 URL: {url}")
    print(f"轮询间隔: {POLL_INTERVAL}秒, 最大次数: {MAX_POLL}")
    print()

    for i in range(MAX_POLL):
        res = requests.get(url, headers=poll_headers)
        print(f"[{i+1}] 状态码: {res.status_code}, 原始响应(前500字符): {res.text[:500]}")

        try:
            result = res.json()
        except Exception as e:
            print(f"[{i+1}] JSON 解析失败: {e}")
            time.sleep(POLL_INTERVAL)
            continue

        if res.status_code != 200:
            print(f"[{i+1}] 请求失败, 状态码: {res.status_code}")
            time.sleep(POLL_INTERVAL)
            continue

        if result.get("code") != 0:
            print(f"[{i+1}] 接口错误: {result.get('msg')}")
            time.sleep(POLL_INTERVAL)
            continue

        data = result.get("data", {})
        # 批量查询返回的是 list
        extract_result = data.get("extract_result", [])

        if extract_result and len(extract_result) > 0:
            item = extract_result[0]
            state = item.get("state", "unknown")
            print(f"[{i+1}] 状态: {state}")

            if state == "done":
                print(f"\n✅ 解析完成!")
                print(f"完整结果:")
                print(json.dumps(result, ensure_ascii=False, indent=2))

                full_zip_url = item.get("full_zip_url", "")
                if full_zip_url:
                    print(f"\n📦 解析结果压缩包: {full_zip_url}")
                return result

            elif state == "failed":
                err_msg = item.get("err_msg", "未知错误")
                print(f"\n❌ 解析失败: {err_msg}")
                print(f"完整结果:")
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return result

            elif state == "running":
                progress = item.get("extract_progress", {})
                extracted = progress.get("extracted_pages", "?")
                total = progress.get("total_pages", "?")
                print(f"    进度: {extracted}/{total} 页")

            elif state == "pending":
                print("    排队中...")

            elif state == "converting":
                print("    格式转换中...")
        else:
            # 可能还没有结果
            print(f"[{i+1}] 等待中... (尚未返回结果)")

        time.sleep(POLL_INTERVAL)

    print(f"\n⏰ 轮询超时，已查询 {MAX_POLL} 次")
    return None


def main():
    print("MinerU API 测试")
    print(f"Token: {TOKEN[:30]}...")
    print(f"文件: {FILE_PATH}")
    print(f"模型: {MODEL_VERSION}")
    print()

    # 检查文件是否存在
    if not os.path.exists(FILE_PATH):
        print(f"❌ 文件不存在: {FILE_PATH}")
        return

    # 步骤1: 获取上传链接
    batch_id, file_urls = step1_get_upload_url()
    if not batch_id:
        return

    # 步骤2: 上传文件
    if not step2_upload_file(file_urls):
        return

    # 步骤3: 轮询结果
    print("\n⏳ 等待服务端处理...")
    time.sleep(5)  # 先等5秒再开始轮询
    result = step3_poll_result(batch_id)

    if result:
        # 保存结果到文件
        output_path = os.path.join(os.path.dirname(FILE_PATH), "output", "mineru_result.json")
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"\n💾 结果已保存到: {output_path}")


if __name__ == "__main__":
    main()
