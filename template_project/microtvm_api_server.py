# Licensed to the Apache Software Foundation (ASF) under one
# or more contributor license agreements.  See the NOTICE file
# distributed with this work for additional information
# regarding copyright ownership.  The ASF licenses this file
# to you under the Apache License, Version 2.0 (the
# "License"); you may not use this file except in compliance
# with the License.  You may obtain a copy of the License at
#
#   http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing,
# software distributed under the License is distributed on an
# "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
# KIND, either express or implied.  See the License for the
# specific language governing permissions and limitations
# under the License.

import fcntl
import multiprocessing
import atexit
import os
import signal
import sys
import shlex
import os.path
import pathlib
import select
import shutil
import subprocess
import tarfile
import tempfile
import time
# import re

import warnings
warnings.simplefilter("ignore", ResourceWarning)
warnings.simplefilter("ignore", DeprecationWarning)
warnings.filterwarnings("ignore", category=DeprecationWarning)
import distutils.util

from tvm.micro.project_api import server

# Common Utils
import os
import logging

_LOG = logging.getLogger(__name__)


def str2bool(value, allow_none=False):
    if value is None:
        assert allow_none, "str2bool received None value while allow_none=False"
        return value
    return bool(value) if isinstance(value, (int, bool)) else bool(distutils.util.strtobool(value))


PRINT = str2bool(os.environ.get("MICROTVM_API_PRINT", False))
_LOG.setLevel(logging.INFO if PRINT else logging.WARNING)

def check_call(cmd_args, *args, quiet: bool = True, **kwargs):
    cwd_str = "" if "cwd" not in kwargs else f" (in cwd: {kwargs['cwd']})"
    _LOG.info("run%s: %s", cwd_str, " ".join(shlex.quote(str(a)) for a in cmd_args))
    if quiet:
        kwargs["stderr"] = subprocess.DEVNULL
        kwargs["stdout"] = subprocess.DEVNULL
    return subprocess.check_call(cmd_args, *args, **kwargs)


def debug_print(*args, **kwargs):
    if PRINT:
        print(*args, **kwargs)

# ---


DBG = str2bool(os.environ.get("MICROTVM_API_DBG", False))

PROJECT_DIR = pathlib.Path(os.path.dirname(__file__) or os.getcwd())

MODEL_LIBRARY_FORMAT_RELPATH = "model.tar"

IS_TEMPLATE = not os.path.exists(os.path.join(PROJECT_DIR, MODEL_LIBRARY_FORMAT_RELPATH))

# Used this size to pass most CRT tests in TVM.
# WORKSPACE_SIZE_BYTES = 4 * 1024 * 1024
WORKSPACE_SIZE_BYTES = 2 * 1024 * 1024
# WORKSPACE_SIZE_BYTES = 1 * 1024 * 1024

CPU_FREQ = 100e6

CMAKEFILE_FILENAME = "CMakeLists.txt"
INI_FILENAME = "etiss.ini"

# The build target given to make
BUILD_TARGET = "build/main"

ARCH = "rv32gc"
ABI = "ilp32d"
TRIPLE = "riscv32-unknown-elf"
TOOLCHAIN = "gcc"
NPROC = int(os.environ.get("NPROC", multiprocessing.cpu_count()))




class Handler(server.ProjectAPIHandler):
    BUILD_TARGET = "build/main"

    def __init__(self):
        super(Handler, self).__init__()
        self._proc = None
        if DBG:
            self.elfdest = tempfile.mkstemp(dir="/tmp/elfs")[1]
            self.outputs = b""

    def server_info_query(self, tvm_version):
        return server.ServerInfo(
            platform_name="host",
            is_template=IS_TEMPLATE,
            model_library_format_path=""
            if IS_TEMPLATE
            else PROJECT_DIR / MODEL_LIBRARY_FORMAT_RELPATH,
            project_options=[
                server.ProjectOption(
                    "verbose",
                    optional=["build"],
                    type="bool",
                    default=False,
                    help="Run make with verbose output",
                ),
                server.ProjectOption(
                    "quiet",
                    optional=["build"],
                    type="bool",
                    default=True,
                    help="Supress all compilation messages",
                ),
                server.ProjectOption(
                    "debug",
                    optional=["build"],
                    type="bool",
                    default=False,
                    help="Build with debugging symbols and -O0",
                ),
                server.ProjectOption(
                    "workspace_size_bytes",
                    optional=["generate_project"],
                    type="int",
                    default=WORKSPACE_SIZE_BYTES,
                    help="Sets the value of TVM_WORKSPACE_SIZE_BYTES.",
                ),
                server.ProjectOption(
                    "arch",
                    optional=["build"],
                    default=ARCH,
                    type="str",
                    help="Name used ARCH.",
                ),
                server.ProjectOption(
                    "abi",
                    optional=["build"],
                    default=ABI,
                    type="str",
                    help="Name used ABI.",
                ),
                server.ProjectOption(
                    "cpu_arch",
                    optional=["generate_project"],
                    # default=None,
                    type="str",
                    help="Name used CPU_ARCH.",
                ),
                server.ProjectOption(
                    "toolchain",
                    optional=["build"],
                    default=TOOLCHAIN,
                    choices=["gcc", "llvm"],
                    type="str",
                    help="Name used TOOLCHAIN.",
                ),
                server.ProjectOption(
                    "llvm_dir",
                    optional=["build"],
                    default=None,
                    type="str",
                    help="Path to LLVM install directory",
                ),
                server.ProjectOption(
                    "gcc_prefix",
                    optional=["build"],
                    default="",
                    type="str",
                    help="Name used COMPILER.",
                ),
                server.ProjectOption(
                    "gcc_name",
                    optional=["build"],
                    default=TRIPLE,
                    type="str",
                    help="Name used COMPILER.",
                ),
                server.ProjectOption(
                    "perf_uarch", optional=["generate_project", "open_transport"],
                    type="str", default="", help="Opt-in pipeline estimator variant, e.g. CV32E40P.",
                ),
                server.ProjectOption(
                    "etiss_args",
                    optional=["open_transport"],
                    default="",
                    type="str",
                    help="TODO.",
                ),
                server.ProjectOption(
                    "etiss_script",
                    required=["open_transport"],
                    type="str",
                    help="Path to run_helper.sh script.",
                ),
                server.ProjectOption(
                    "cpu_freq",
                    optional=["generate_project", "build"],  # TODO: check
                    type="int",
                    default=CPU_FREQ,
                    help="Sets the value of ETISS_CPU_FREQ_HZ.",
                ),
                server.ProjectOption(
                    "instr_trace",
                    optional=["open_transport"],
                    type="bool",
                    default=False,
                    help="Write instruction trace to file",
                ),
                server.ProjectOption(
                    "mem_trace",
                    optional=["open_transport"],
                    type="bool",
                    default=False,
                    help="Write memory trace to file",
                ),
                server.ProjectOption(
                    "support_dir",
                    optional=["generate_project", "build"],
                    default=None,
                    type="str",
                    help="Path to support directory",
                ),
            ],
        )

    # These files and directories will be recursively copied into generated projects from the CRT.
    CRT_COPY_ITEMS = ("include", "CMakeLists.txt", "src")

    def _populate_cmake(
        self,
        cmakefile_template_path: pathlib.Path,
        cmakefile_path: pathlib.Path,
        memory_size: int,
        verbose: bool,
    ):
        """Generate CMakeList file from template."""

        with open(cmakefile_path, "w") as cmakefile_f:
            with open(cmakefile_template_path, "r") as cmakefile_template_f:
                for line in cmakefile_template_f:
                    cmakefile_f.write(line)
                cmakefile_f.write(
                    f"target_compile_definitions(main PUBLIC -DTVM_WORKSPACE_SIZE_BYTES={memory_size})\n"
                )
                if verbose:
                    cmakefile_f.write(f"set(CMAKE_VERBOSE_MAKEFILE TRUE)\n")

    def _populate_ini(
        self,
        ini_template_path: pathlib.Path,
        ini_path: pathlib.Path,
        cpu_arch: str = None,
        instr_trace: bool = None,
        mem_trace: bool = None,
        # TODO: gdbserver
    ):
        """Generate etiss.ini file from template."""

        with open(ini_path, "w") as ini_f:
            with open(ini_template_path, "r") as ini_template_f:
                for line in ini_template_f:
                    ini_f.write(line)
                # ini_f.write("[StringConfigurations]\n")
                if cpu_arch not in [None, "None"]:
                    ini_f.write(f"arch.cpu={cpu_arch}\n")
                    # return
                if mem_trace:
                    ini_f.write("[BoolConfigurations]\n")
                if mem_trace:
                    ini_f.write("simple_mem_system.print_dbus_access=true\n")
                    ini_f.write("simple_mem_system.print_to_file=true\n")
                if instr_trace:
                    ini_f.write("[Plugin PrintInstruction]\n")
                    # ini_f.write("plugin.printinstruction.print_to_file=true\n")
                    ini_f.write("plugin.printinstruction.print_to_file=true\n")

    def generate_project(self, model_library_format_path, standalone_crt_dir, project_dir, options):
        # Make project directory.
        project_dir.mkdir(parents=True)
        current_dir = pathlib.Path(__file__).parent.absolute()

        # Copy ourselves to the generated project. TVM may perform further build steps on the generated project
        # by launching the copy.
        shutil.copy2(__file__, project_dir / os.path.basename(__file__))

        # Place Model Library Format tarball in the special location, which this script uses to decide
        # whether it's being invoked in a template or generated project.
        project_model_library_format_path = project_dir / MODEL_LIBRARY_FORMAT_RELPATH
        shutil.copy2(model_library_format_path, project_model_library_format_path)

        # Extract Model Library Format tarball.into <project_dir>/model.
        extract_path = project_dir / project_model_library_format_path.stem
        with tarfile.TarFile(project_model_library_format_path) as tf:
            os.makedirs(extract_path)
            tf.extractall(path=extract_path)

        # Opt-in: rdcycle must use the performance estimator, not functional ETISS time.
        if options.get("perf_uarch"):
            uarch = options["perf_uarch"]
            if not isinstance(uarch, str) or not uarch.replace("_", "").isalnum():
                raise ValueError("Invalid perf_uarch")
            expected_cpu = {"CV32E40P": "RV32IMACFD", "CV32E40PXCFU0": "RV32IMACFDXCFU0"}.get(uarch)
            xlen = int(options.get("arch", ARCH)[2:4])
            actual_cpu = options.get("cpu_arch") or f"RV{xlen}IMACFD"
            if expected_cpu and actual_cpu != expected_cpu:
                raise ValueError(f"{uarch} monitor requires {expected_cpu}, got {actual_cpu}")

        # Populate CRT.
        crt_path = project_dir / "crt"
        os.mkdir(crt_path)
        for item in self.CRT_COPY_ITEMS:
            src_path = standalone_crt_dir / item
            dst_path = crt_path / item
            if os.path.isdir(src_path):
                shutil.copytree(src_path, dst_path)
            else:
                shutil.copy2(src_path, dst_path)

        # Populate CMake file
        self._populate_cmake(
            current_dir / f"{CMAKEFILE_FILENAME}.template",
            project_dir / CMAKEFILE_FILENAME,
            options.get("workspace_size_bytes", WORKSPACE_SIZE_BYTES),
            str2bool(options.get("verbose"), False),
        )
        cmake_path = project_dir / "cmake"
        os.mkdir(cmake_path)
        shutil.copytree(current_dir / "cmake", cmake_path, dirs_exist_ok=True)

        support_path = project_dir / "support"
        os.mkdir(support_path)
        default_support_dir = current_dir / "support"
        support_dir = options.get("support_dir", default_support_dir)
        assert support_dir is not None
        assert pathlib.Path(support_dir).is_dir(), f"Missing: {support_dir}"
        shutil.copytree(support_dir, support_path, dirs_exist_ok=True)

        # Populate crt-config.h
        crt_config_dir = project_dir / "crt_config"
        crt_config_dir.mkdir()
        shutil.copy2(
            current_dir / "crt_config" / "crt_config.h",
            crt_config_dir / "crt_config.h",
        )

        # Populate src/
        src_dir = project_dir / "src"
        src_dir.mkdir()
        shutil.copy2(
            current_dir / "src" / "main.cc",
            src_dir / "main.cc",
        )
        shutil.copy2(
            current_dir / "src" / "platform.cc",
            src_dir / "platform.cc",
        )

        # Copy etiss.ini
        xlen = int(options.get("arch", ARCH)[2:4])
        instr_trace = options.get("instr_trace", False)
        mem_trace = options.get("mem_trace", False)
        default_cpu_arch = f"RV{xlen}IMACFD"
        self._populate_ini(
            current_dir / f"etiss.ini.template",
            project_dir / INI_FILENAME,
            cpu_arch=options.get("cpu_arch", default_cpu_arch),
            instr_trace=instr_trace,
            mem_trace=mem_trace,
        )
        if options.get("perf_uarch"):
            with open(project_dir / INI_FILENAME, "a") as ini_f:
                ini_f.write("\n[Plugin PerformanceEstimatorPlugin]\n")
                ini_f.write(f"plugin.perfEst.uArch={options['perf_uarch']}\n")


    def build(self, options):
        debug_print("build")
        build_dir = PROJECT_DIR / "build"
        build_dir.mkdir()
        cmake_args = []
        debug = options.get("debug", False)
        build_type = "Debug" if debug else "Release"
        cmake_args.append(f"-DCMAKE_BUILD_TYPE={build_type}")
        cpu_freq = options.get("cpu_freq", CPU_FREQ)
        cmake_args.append(f"-DETISS_CPU_FREQ_HZ={cpu_freq}")
        cmake_args.append("-DTOOLCHAIN=" + options.get("toolchain", TOOLCHAIN))
        llvm_dir = options.get("llvm_dir", None)
        if llvm_dir:
            cmake_args.append("-DLLVM_DIR=" + llvm_dir)
        cmake_args.append("-DRISCV_ARCH=" + options.get("arch", ARCH))
        cmake_args.append("-DRISCV_ABI=" + options.get("abi", ABI))
        cmake_args.append("-DRISCV_ABI=" + options.get("abi", ABI))
        cmake_args.append("-DRISCV_ELF_GCC_PREFIX=" + options.get("gcc_prefix", ""))
        cmake_args.append("-DRISCV_ELF_GCC_BASENAME=" + options.get("gcc_name", TRIPLE))
        # default_support_dir = current_dir / "support"
        # cmake_args.append(f"-DSUPPORT_DIR=" + options.get("support_dir", default_support_dir))
        # print("cmake_args", cmake_args)
        quiet = str2bool(options.get("quiet"), True)
        check_call(["cmake", "-S", PROJECT_DIR, "-B", build_dir, *cmake_args], cwd=build_dir, quiet=quiet)
        check_call(["cmake", "--build", build_dir, f"-j{NPROC}"], cwd=build_dir, quiet=quiet)

    def flash(self, options):
        pass  # Flashing does nothing on host.

    def _set_nonblock(self, fd):
        flag = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flag | os.O_NONBLOCK)
        new_flag = fcntl.fcntl(fd, fcntl.F_GETFL)
        assert (new_flag & os.O_NONBLOCK) != 0, "Cannot set file descriptor {fd} to non-blocking"

    def open_transport(self, options):
        debug_print("open_transport")
        # self._proc = subprocess.Popen(
        #     [self.BUILD_TARGET], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0
        # )
        # print("PROJECT_DIR", PROJECT_DIR)
        args = []
        etiss_script = options.get("etiss_script")
        assert etiss_script is not None
        if DBG:
            shutil.copyfile(os.path.join(PROJECT_DIR, self.BUILD_TARGET), self.elfdest)
        if options.get("perf_uarch"):
            prefix = pathlib.Path(etiss_script).resolve().parent.parent
            libraries = list((prefix / "lib").rglob("libSoftwareEval.so"))
            if len(libraries) != 1:
                raise RuntimeError("etiss_perf requires an installed SoftwareEval plugin with the native estimated-cycle CSR interface")
            symbols = subprocess.check_output(["nm", "-D", "-C", str(libraries[0])], text=True)
            if "PerformanceEstimatorPlugin::getEstimatedCycleCount()" not in symbols:
                raise RuntimeError("etiss_perf plugin lacks the native estimated-cycle CSR interface; rebuild etiss-perf-sim")
            counters = prefix / "include/jit/etiss/jit/libCSRCounters.so"
            if not counters.is_file():
                raise RuntimeError("etiss_perf CSRCounters library is missing")
            symbols = subprocess.check_output(["nm", "-D", str(counters)], text=True)
            if "etiss_estimated_cycle_counter_abi_v1" not in symbols:
                raise RuntimeError("etiss_perf CSRCounters lacks typed plugin metadata support; rebuild ETISS and SoftwareEval together")
        args.append(etiss_script)
        args.append(self.BUILD_TARGET)
        args.extend(options.get("etiss_args", []))
        ini_path = "etiss.ini"
        args.append("-i" + ini_path)
        # args.append("tgdb")
        # args.append("noattach")
        # print("args", args)
        # time.sleep(30)
        # input("?")
        # TODO: cwd
        # print("CWD", os.getcwd())
        # input(">")
        self._proc = subprocess.Popen(
            args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            preexec_fn=os.setsid,
            # cwd=PROJECT_DIR
        )
        # print("A")
        self._set_nonblock(self._proc.stdin.fileno())
        self._set_nonblock(self._proc.stdout.fileno())
        self._drain_until_rpc_start()
        # while True:
        #     self.read_transport(1000, 10.0)
        #     time.sleep(1)
        # input("?")
        atexit.register(lambda: self.close_transport())
        return server.TransportTimeouts(
            session_start_retry_timeout_sec=0,
            session_start_timeout_sec=0,
            session_established_timeout_sec=0,
        )

    def close_transport(self):
        debug_print("close_transport")
        if DBG:
            outfile = str(self.elfdest) + ".out"
            with open(outfile, "wb") as f:
                f.write(self.outputs)
        if self._proc is not None:
            proc = self._proc
            pgrp = os.getpgid(proc.pid)
            self._proc = None
            proc.terminate()
            proc.kill()
            proc.wait()
            os.killpg(pgrp, signal.SIGKILL)

    def _await_ready(self, rlist, wlist, timeout_sec=None, end_time=None):
        if timeout_sec is None and end_time is not None:
            timeout_sec = max(0, end_time - time.monotonic())

        rlist, wlist, xlist = select.select(rlist, wlist, rlist + wlist, timeout_sec)
        if not rlist and not wlist and not xlist:
            raise server.IoTimeoutError()

        return True

    def _drain_until_rpc_start(self, timeout=10.0):
        debug_print("_drain_until_rpc_start")
        end = time.time() + timeout
        hist = b""
        while time.time() < end:
            fd = self._proc.stdout.fileno()
            r, _, _ = select.select([fd], [], [], 0.05)
            if not r:
                continue

            b = os.read(fd, 1)
            hist += b
            if not b:
                continue

            if b == b'\xfe':
                # push back into buffer
                self._rx_buffer = b
                return

        raise RuntimeError("RPC start byte not found")

    def read_transport(self, n, timeout_sec):
        debug_print("read_transport", n)
        if self._rx_buffer:
            data = self._rx_buffer
            self._rx_buffer = b""
            debug_print("ret", data)
            return data

        if self._proc is None:
            raise server.TransportClosedError()

        fd = self._proc.stdout.fileno()
        end_time = None if timeout_sec is None else time.monotonic() + timeout_sec

        chunks = []
        total_read = 0

        while total_read < n:
            self._await_ready([fd], [], end_time=end_time)

            try:
                chunk = os.read(fd, n - total_read)
            except BrokenPipeError:
                chunk = b""

            if not chunk:
                self.close_transport()
                raise server.TransportClosedError()

            chunks.append(chunk)
            total_read += len(chunk)

        data = b"".join(chunks)
        assert len(data) == n

        debug_print("ret", data, len(data))
        if DBG:
            self.outputs += data

        return data

    def write_transport(self, data, timeout_sec):
        debug_print("write_transport", data, len(data))
        if self._proc is None:
            raise server.TransportClosedError()

        fd = self._proc.stdin.fileno()
        end_time = None if timeout_sec is None else time.monotonic() + timeout_sec

        while data:
            self._await_ready([], [fd], end_time=end_time)
            try:
                num_written = os.write(fd, data)
            except BrokenPipeError:
                num_written = 0

            if not num_written:
                self.disconnect_transport()
                raise server.TransportClosedError()

            data = data[num_written:]


if __name__ == "__main__":
    server.main(Handler())
