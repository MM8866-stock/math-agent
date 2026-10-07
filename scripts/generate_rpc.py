"""Pinned, deterministic RPC generation; outputs are never hand-patched."""
import argparse
import hashlib
import importlib.metadata
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PROTO = "python_capabilities/v1/python_capabilities.proto"
VERSIONS = {"grpcio": "1.80.0", "grpcio-tools": "1.80.0", "protobuf": "6.31.1"}


def run(args, **kwargs):
    """执行子进程命令，非零退出即抛错，最长等待 300 秒。"""
    subprocess.run(args, check=True, timeout=300, **kwargs)


def snapshot(path, suffix):
    """递归读取目录下匹配后缀的文件，返回相对路径到字节内容的映射。"""
    return {p.relative_to(path).as_posix(): p.read_bytes() for p in path.rglob(suffix) if p.is_file()}


def main():
    """校验 grpcio 等版本与两次生成的一致性、比对 Java 描述符，再按 --check/--write 处理生成产物。"""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--write", action="store_true")
    args = parser.parse_args()
    for name, expected in VERSIONS.items():
        actual = importlib.metadata.version(name)
        if actual != expected:
            raise SystemExit(f"RPC_GENERATOR_VERSION: {name} {actual} != {expected}")
    from google.protobuf import descriptor_pb2
    import grpc_tools

    scratch = os.environ.get("PI_SCRATCH_DIR") or os.environ.get("TMPDIR")
    if not scratch:
        raise SystemExit("RPC_SCRATCH_REQUIRED")
    with tempfile.TemporaryDirectory(prefix="rpc-gen-", dir=scratch) as tmp:
        base = Path(tmp)
        for variant in ("a", "b"):
            out = base / variant
            out.mkdir()
            run([sys.executable, "-m", "grpc_tools.protoc", f"-I{ROOT / 'contracts'}",
                 f"-I{Path(grpc_tools.__file__).parent / '_proto'}", f"--python_out={out}",
                 f"--grpc_python_out={out}", f"--descriptor_set_out={out / 'descriptor.pb'}",
                 "--include_imports", PROTO])
        if snapshot(base / "a", "*") != snapshot(base / "b", "*"):
            raise SystemExit("RPC_NONDETERMINISTIC")
        env = dict(os.environ, PYTHONPATH=str(base / "a") + os.pathsep + os.environ.get("PYTHONPATH", ""))
        run([sys.executable, "-c", "from python_capabilities.v1 import python_capabilities_pb2, python_capabilities_pb2_grpc"], env=env, cwd=base)
        java = base / "java"
        run([str(ROOT / "backend-java/mvnw"), "-f", str(ROOT / "backend-java/pom.xml"),
             "-B", "-ntp", f"-Drpc.build.directory={java}", "compile"], cwd=ROOT)
        # Both protoc releases must produce the identical descriptor, not only a matching name.
        py_desc = descriptor_pb2.FileDescriptorSet.FromString((base / "a/descriptor.pb").read_bytes())
        java_desc = descriptor_pb2.FileDescriptorSet.FromString((java / "generated-resources/protobuf/descriptor-sets/python-capabilities.pb").read_bytes())
        def canonical(desc):
            files = sorted(desc.file, key=lambda f: f.name)
            for file in files:
                file.ClearField("source_code_info")
            return descriptor_pb2.FileDescriptorSet(file=files).SerializeToString(deterministic=True)
        descriptor = canonical(py_desc)
        if descriptor != canonical(java_desc):
            raise SystemExit("RPC_DESCRIPTOR_MISMATCH")
        generated = snapshot(base / "a/python_capabilities", "*.py")
        destination = ROOT / "backend/python_capabilities"
        if args.check and generated != snapshot(destination, "*.py"):
            raise SystemExit("RPC_GENERATED_DRIFT: run --write")
        if args.write:
            # Only these generated directories are writable; never the source proto.
            for name, data in generated.items():
                output = destination / name
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(data)
            for language in ("java", "grpc-java"):
                source = java / "generated-sources/protobuf" / language
                target = ROOT / "backend-java/target/generated-sources/protobuf" / language
                shutil.copytree(source, target, dirs_exist_ok=True)
        print("RPC_GENERATION_OK", "mode=" + ("check" if args.check else "write"),
              "descriptor_sha256=" + hashlib.sha256(descriptor).hexdigest(), VERSIONS)


if __name__ == "__main__":
    main()
