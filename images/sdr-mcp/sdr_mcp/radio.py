"""Exclusive access to the dongle, through the rtl-sdr command line tools."""

import asyncio
import contextlib
import os
import time


class RadioError(Exception):
    """A failure whose message is meant for the MCP client."""


class Radio:
    def __init__(self) -> None:
        self.serial = os.environ.get("RTLSDR_SERIAL", "")
        self.ppm = int(os.environ.get("RTLSDR_PPM") or 0)
        self._job: tuple[str, float] | None = None

    @property
    def busy(self) -> str | None:
        if self._job is None:
            return None
        name, started = self._job
        return f"{name}, running for {time.monotonic() - started:.0f} s"

    @contextlib.contextmanager
    def claim(self, name: str):
        # A dongle has one user at a time. Fail fast instead of queueing: the client can retry.
        # Public so tools that run several processes of their own (grgsm + tshark) can hold it too.
        if self._job is not None:
            raise RadioError(f"The dongle is busy ({self.busy}). Try again when it has finished.")
        self._job = (name, time.monotonic())
        try:
            yield
        finally:
            self._job = None

    def _device_args(self, tool: str) -> list[str]:
        args = []
        if self.serial:
            args += ["-d", f":{self.serial}" if tool == "rtl_433" else self.serial]
        # rtl_* reject or complain about -p 0; rtl_test has a different meaning for -p.
        if self.ppm and tool != "rtl_test":
            args += ["-p", str(self.ppm)]
        return args

    async def run(self, tool: str, args: list[str], timeout: float) -> tuple[bytes, str]:
        """Run one tool to completion and return (stdout, stderr)."""
        with self.claim(tool):
            proc = await asyncio.create_subprocess_exec(
                tool,
                *self._device_args(tool),
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout)
            except asyncio.TimeoutError:
                raise RadioError(f"{tool} did not finish within {timeout:.0f} s and was stopped.") from None
            finally:
                # Also on client cancellation: never leave a process holding the dongle.
                if proc.returncode is None:
                    await asyncio.shield(self.stop(proc))
        stderr = err.decode(errors="replace")
        for marker in ("No supported devices found", "No matching devices found", "usb_open error",
                       "usb_claim_interface error", "Failed to open rtlsdr device"):
            if marker in stderr:
                raise RadioError(f"{tool} could not open the dongle: {marker}.\n{stderr.strip()[-600:]}")
        if proc.returncode != 0 and not out:
            raise RadioError(f"{tool} exited with {proc.returncode}:\n{stderr.strip()[-600:]}")
        return out, stderr

    @staticmethod
    async def stop(proc: asyncio.subprocess.Process) -> None:
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 5)
        except asyncio.TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()
