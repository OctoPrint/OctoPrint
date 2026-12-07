import copy
import logging
import os
from collections.abc import Callable
from gettext import gettext
from typing import TYPE_CHECKING, Any

import octoprint.util as util
from octoprint.events import Events, eventManager
from octoprint.filemanager import valid_file_type
from octoprint.filemanager.destinations import FileDestinations
from octoprint.filemanager.storage import StorageCapabilities
from octoprint.printer import (
    CommunicationHealth,
    ConnectedPrinterCapabilities,
    ErrorInformation,
    FirmwareInformation,
    PrinterFile,
    PrinterFilesError,
    PrinterFilesMixin,
    PrinterFilesUnavailableError,
    UnknownScript,
)
from octoprint.printer.connection import (
    ConnectedPrinter,
    ConnectedPrinterState,
)
from octoprint.printer.job import JobProgress, PrintJob, UploadJob

from .ports import is_stable_id, resolve_port
from .serial_comm import (
    PORT_AUTO,
    MachineCom,
    baudrateList,
    serialList,
    serialPortDescriptors,
    serialPortInfos,
)

if TYPE_CHECKING:
    from octoprint.events import EventManager
    from octoprint.filemanager import FileManager
    from octoprint.plugin import PluginManager, PluginSettings


class ConnectedSerialPrinter(ConnectedPrinter, PrinterFilesMixin):
    connector = "serial"
    name = "Serial Connection"

    printer_capabilities = ConnectedPrinterCapabilities(
        job_on_hold=True, temperature_offsets=True
    )

    storage_capabilities = StorageCapabilities(
        write_file=True, remove_file=True, metadata=True, concurrent_printing=False
    )

    # injected by plugin
    _event_bus: "EventManager" = None
    _file_manager: "FileManager" = None
    _plugin_settings: "PluginSettings" = None
    _plugin_manager: "PluginManager" = None
    _serial_logger: logging.Logger = None
    # /injected

    @classmethod
    def connection_options(cls) -> dict:
        return {
            "port": serialList(),
            "baudrate": baudrateList(),
            # additive option for clients that want to show a human readable
            # label while storing a stable USB identifier
            "portDescriptors": serialPortDescriptors(),
        }

    @classmethod
    def connection_preconditions_met(cls, params: dict[str, Any]) -> bool:
        port = params.get("port")
        if is_stable_id(port):
            # a stable identifier can only be connected to if the device it
            # describes is currently available
            return resolve_port(port, serialPortInfos()) is not None

        serials = serialList()
        return len(serials) > 0 and (not port or port == PORT_AUTO or port in serials)

    STATE_LOOKUP = {
        MachineCom.STATE_CANCELLING: ConnectedPrinterState.CANCELLING,
        MachineCom.STATE_CLOSED: ConnectedPrinterState.CLOSED,
        MachineCom.STATE_CLOSED_WITH_ERROR: ConnectedPrinterState.CLOSED_WITH_ERROR,
        MachineCom.STATE_CONNECTING: ConnectedPrinterState.CONNECTING,
        MachineCom.STATE_DETECT_SERIAL: ConnectedPrinterState.DETECTING,
        MachineCom.STATE_ERROR: ConnectedPrinterState.ERROR,
        MachineCom.STATE_FINISHING: ConnectedPrinterState.FINISHING,
        MachineCom.STATE_OPEN_SERIAL: ConnectedPrinterState.CONNECTING,
        MachineCom.STATE_OPERATIONAL: ConnectedPrinterState.OPERATIONAL,
        MachineCom.STATE_PAUSED: ConnectedPrinterState.PAUSED,
        MachineCom.STATE_PAUSING: ConnectedPrinterState.PAUSING,
        MachineCom.STATE_PRINTING: ConnectedPrinterState.PRINTING,
        MachineCom.STATE_RESUMING: ConnectedPrinterState.RESUMING,
        MachineCom.STATE_STARTING: ConnectedPrinterState.STARTING,
        MachineCom.STATE_TRANSFERING_FILE: ConnectedPrinterState.TRANSFERRING_FILE,
    }

    def __init__(
        self,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)

        self._port = kwargs.get("port")
        self._baudrate = kwargs.get("baudrate")

        self._comm = None

        self._progress_callback = None
        self._last_position = None

        self._files_case_sensitive = self._plugin_settings.get_boolean(
            ["sdCaseSensitive"]
        )

    @property
    def current_storage_capabilities(self):
        return self.storage_capabilities.model_copy(
            update={
                "write_file": self._plugin_settings.get_boolean(["enableUploadToSd"])
                and self.is_ready()
            }
        )

    @property
    def connection_parameters(self):
        parameters = super().connection_parameters
        parameters.update(
            {
                "port": self._port,
                "baudrate": self._baudrate,
            }
        )
        return parameters

    @property
    def job_status_interval(self):
        return self._plugin_settings.get_float(["timeout", "sdStatus"])

    def connect(self, *args, **kwargs):
        if self._comm is not None:
            return

        from . import SerialLogHandler

        SerialLogHandler.arm_rollover()

        if not self._serial_logger.isEnabledFor(logging.DEBUG):
            # if serial.log is not enabled, log a line to explain that to reduce "serial.log is empty" in tickets...
            self._serial_logger.info(
                "serial.log is currently not enabled, you can enable it via Settings > Serial Connection > Log communication to serial.log"
            )

        port = self._port
        if is_stable_id(port):
            resolved = resolve_port(port, serialPortInfos())
            if resolved is not None:
                self._logger.info(f"Resolved stable port identifier {port} to {resolved}")
                port = resolved
            else:
                self._logger.warning(
                    f"Could not resolve stable port identifier {port} to a currently available serial port"
                )

        self._comm = MachineCom(
            self._profile,
            port=port,
            baudrate=self._baudrate,
            callback=self,
            settings=self._plugin_settings,
            plugin_manager=self._plugin_manager,
        )
        self._comm.start()

        # send an initial tool update
        self._listener.on_printer_position_changed({"t": self._comm.getCurrentTool()})

    def disconnect(self, *args, **kwargs):
        if self._comm is not None:
            self._comm.close()

    def emergency_stop(self, *args, **kwargs):
        self.commands("M112", tags=kwargs.get("tags", set()))

    def job_on_hold(self, blocking=True, *args, **kwargs):
        if self._comm is None:
            raise RuntimeError("No connection to the printer")
        return self._comm.job_put_on_hold(blocking=blocking)

    def set_job_on_hold(self, value, blocking=True, *args, **kwargs):
        if self._comm is None:
            raise RuntimeError("No connection to the printer")
        return self._comm.set_job_on_hold(value, blocking=blocking)

    def repair_communication(self, *args, **kwargs):
        if self._comm is None:
            return

        self._comm.fakeOk()

    @property
    def communication_health(self) -> CommunicationHealth:
        if self._comm is None:
            return CommunicationHealth(errors=0, total=0, critical=False)

        ratio_start = self._plugin_settings.get_int(["resendRatioStart"])
        ratio_threshold = self._plugin_settings.get_int(["resendRatioThreshold"])

        total = self._comm.transmitted_lines
        resends = self._comm.received_resends
        critical = total >= ratio_start and (resends * 100 / total) >= ratio_threshold

        return CommunicationHealth(
            errors=self._comm.received_resends,
            total=self._comm.transmitted_lines,
            critical=critical,
        )

    def commands(self, *commands, tags=None, force=False, **kwargs):
        """
        Sends one or more gcode commands to the printer.
        """
        if self._comm is None:
            return

        if len(commands) == 1 and isinstance(commands[0], (list, tuple)):
            commands = commands[0]

        for command in commands:
            self._comm.sendCommand(command, tags=tags, force=force)

    def script(
        self, name, context=None, must_be_set=True, part_of_job=False, *args, **kwargs
    ):
        if self._comm is None:
            return

        if name is None or not name:
            raise ValueError("name must be set")

        # .capitalize() will lowercase all letters but the first
        # this code preserves existing CamelCase
        event_name = name[0].upper() + name[1:]

        event_start = f"GcodeScript{event_name}Running"
        payload = context.get("event", None) if isinstance(context, dict) else None

        eventManager().fire(event_start, payload)

        result = self._comm.sendGcodeScript(
            name,
            part_of_job=part_of_job,
            replacements=context,
            tags=kwargs.get("tags"),
        )
        if not result and must_be_set:
            raise UnknownScript(name)

        event_end = f"GcodeScript{event_name}Finished"
        eventManager().fire(event_end, payload)

    def jog(self, axes, relative=True, speed=None, *args, **kwargs):
        command = "G0 {}".format(
            " ".join([f"{axis.upper()}{amt}" for axis, amt in axes.items()])
        )

        if speed is None:
            speed = min(self._profile["axes"][axis]["speed"] for axis in axes)

        if speed and not isinstance(speed, bool):
            command += f" F{speed}"

        if relative:
            commands = ["G91", command, "G90"]
        else:
            commands = ["G90", command]

        self.commands(*commands, tags=kwargs.get("tags", set()) | {"trigger:printer.jog"})

    def home(self, axes, *args, **kwargs):
        self.commands(
            "G91",
            "G28 {}".format(" ".join(f"{x.upper()}0" for x in axes)),
            "G90",
            tags=kwargs.get("tags", set()) | {"trigger:printer.home"},
        )

    def extrude(self, amount, speed=None, *args, **kwargs):
        # Use specified speed (if any)
        max_e_speed = self._profile["axes"]["e"]["speed"]

        if speed is None:
            # No speed was specified so default to value configured in printer profile
            extrusion_speed = max_e_speed
        else:
            # Make sure that specified value is not greater than maximum as defined in printer profile
            extrusion_speed = min([speed, max_e_speed])

        self.commands(
            "G91",
            "M83",
            f"G1 E{amount} F{extrusion_speed}",
            "M82",
            "G90",
            tags=kwargs.get("tags", set()) | {"trigger:printer.extrude"},
        )

    def change_tool(self, tool, *args, **kwargs):
        tool = int(tool[len("tool") :])
        self.commands(
            f"T{tool}",
            tags=kwargs.get("tags", set()) | {"trigger:printer.change_tool"},
        )

    def set_temperature(self, heater, value, tags=None, *args, **kwargs):
        if heater == "tool":
            # set current tool, whatever that might be
            self.commands(f"M104 S{value}", tags=tags)

        elif heater.startswith("tool"):
            # set specific tool
            extruder_count = self._profile["extruder"]["count"]
            shared_nozzle = self._profile["extruder"]["sharedNozzle"]
            if extruder_count > 1 and not shared_nozzle:
                toolNum = int(heater[len("tool") :])
                self.commands(f"M104 T{toolNum} S{value}", tags=tags)
            else:
                self.commands(f"M104 S{value}", tags=tags)

        elif heater == "bed":
            self.commands(f"M140 S{value}", tags=tags)

        elif heater == "chamber":
            self.commands(f"M141 S{value}", tags=tags)

    def set_temperature_offset(self, offsets=None, tags=None, *args, **kwargs):
        if self._comm is None:
            return

        self._comm.setTemperatureOffset(offsets)

    @property
    def temperature_offsets(self) -> dict:
        if self._comm is None:
            return {}

        return copy.deepcopy(self._comm.getOffsets())

    def feed_rate(self, factor, tags=None, *args, **kwargs):
        self.commands(
            f"M220 S{factor}",
            tags=tags,
        )

    def flow_rate(self, factor, tags=None, *args, **kwargs):
        self.commands(
            f"M221 S{factor}",
            tags=tags,
        )

    def set_job(
        self,
        job: PrintJob | None,
        tags=None,
        user=None,
        *args,
        **kwargs,
    ):
        if self._comm is None or not self.is_ready():
            self._logger.info(
                "Cannot change job: printer not connected or currently busy"
            )
            return

        if job is None:
            # shortcut for deselecting
            self._comm.unselectFile()
            super().set_job(job)
            return

        if user is None:
            user = job.owner

        self._comm.selectFile(
            job.path if job.storage != FileDestinations.LOCAL else job.path_on_disk,
            job.storage != FileDestinations.LOCAL,
            user=user,
            tags=tags,
        )

    def supports_job(self, job: PrintJob) -> bool:
        if not valid_file_type(job.path, type="machinecode"):
            return False

        if job.storage not in {FileDestinations.LOCAL, FileDestinations.PRINTER}:
            return False

        if job.storage != FileDestinations.PRINTER and (
            job.path_on_disk is None or not os.path.isfile(job.path_on_disk)
        ):
            return False

        return True

    @property
    def job_progress(self) -> JobProgress | None:
        try:
            progress = self._comm.getPrintProgress()
            pos = self._comm.getPrintFilepos()
            elapsed = self._comm.getPrintTime()
            cleaned_elapsed = self._comm.getCleanedPrintTime()
            left_estimate = self._comm.getPrintTimeLeft()
        except AttributeError:
            # self._comm is None
            return None

        job = self.current_job
        if job is None:
            return None

        return JobProgress(
            job=job,
            progress=progress,
            pos=pos,
            elapsed=elapsed,
            cleaned_elapsed=cleaned_elapsed,
            left_estimate=left_estimate,
        )

    def get_file_position(self):
        if self._comm is None:
            return None

        if self._job is None:
            return None

        return self._comm.getFilePosition()

    def start_print(self, pos=None, user=None, tags=None, *args, **kwargs):
        self._comm.startPrint(
            pos=pos,
            user=user,
            tags=tags,
        )

    def pause_print(self, user=None, tags=None, *args, **kwargs):
        """
        Pause the current printjob.
        """
        if self._comm is None:
            return

        if self._comm.isPaused():
            return

        self._comm.setPause(
            True,
            user=user,
            tags=tags,
        )

    def resume_print(self, user=None, tags=None, *args, **kwargs):
        """
        Resume the current printjob.
        """
        if self._comm is None:
            return

        if not self._comm.isPaused():
            return

        self._comm.setPause(
            False,
            user=user,
            tags=tags,
        )

    def cancel_print(self, user=None, tags=None, *args, **kwargs):
        """
        Cancel the current printjob.
        """
        if self._comm is None:
            return

        # tell comm layer to cancel - will also trigger our cancelled handler
        # for further processing
        self._comm.cancelPrint(user=user, tags=tags)

    def log_lines(self, *lines):
        for line in lines:
            self._serial_logger.debug(line)
        self._listener.on_printer_logs(
            util.to_unicode("\n".join(lines), "utf-8", errors="replace")
        )

    def get_state_string(self, state: ConnectedPrinterState | None = None):
        if state is None:
            state = self.state

        state_str = super().get_state_string(state=state)

        if self._comm:
            if state == ConnectedPrinterState.DETECTING:
                return gettext("Detecting serial connection")
            elif state == ConnectedPrinterState.STARTING:
                if self._comm.isSdFileSelected():
                    return gettext("Starting print from SD")
                elif self._comm.isStreaming():
                    return gettext("Starting to send file to SD")
            elif state == ConnectedPrinterState.PRINTING:
                if self._comm.isSdFileSelected():
                    return gettext("Printing from SD")
                elif self._comm.isStreaming():
                    return gettext("Sending file to SD")
            elif state == ConnectedPrinterState.TRANSFERRING_FILE:
                return gettext("Transferring file to SD")

        return state_str

    def get_error(self):
        if self._comm is None:
            return ""
        else:
            return self._comm.getErrorString()

    def is_ready(self, *args, **kwargs):
        return (
            self.is_operational()
            and not self.is_printing()
            and not self.state == ConnectedPrinterState.TRANSFERRING_FILE
            and not self.state == ConnectedPrinterState.PAUSED
        )

    @property
    def cancel_position(self) -> dict | None:
        if self._comm is None:
            return None
        pos = self._comm.cancel_position
        return pos if pos is None else pos.as_dict()

    @property
    def pause_position(self) -> dict | None:
        if self._comm is None:
            return None
        pos = self._comm.pause_position
        return pos if pos is None else pos.as_dict()

    # ~~ sd file handling

    @property
    def printer_files_mounted(self):
        if self._comm is None:
            return False
        return self._comm.isSdReady()

    def refresh_printer_files(self, blocking=False, timeout=10, *args, **kwargs):
        self._comm.refreshSdFiles(blocking=blocking, timeout=timeout)

    def get_printer_files(self, refresh=False, *args, **kwargs) -> list[PrinterFile]:
        if not self.printer_files_mounted:
            return []

        if refresh:
            self.refresh_printer_files(blocking=True)

        files = self._comm.getSdFiles()

        result = []
        for f in files:
            pf = PrinterFile(path=f[0], display=f[2], size=f[1], date=f[3])
            if (
                pf.size is None
                and self._job
                and self._job.storage == FileDestinations.PRINTER
                and self._job.path == pf.path
            ):
                pf.size = self._job.size
            result.append(pf)
        return result

    def get_printer_file(
        self, path: str, refresh: bool = False, *args, **kwargs
    ) -> PrinterFile | None:
        files = self.get_printer_files(refresh=refresh)
        for f in files:
            if f.path == path or (
                not self._files_case_sensitive and f.path.lower() == path.lower()
            ):
                return f
        else:
            return None

    def upload_printer_file(
        self,
        source,
        target,
        progress_callback: Callable | None = None,
        *args,
        **kwargs,
    ) -> str:
        if progress_callback is not None:
            self._progress_callback = progress_callback

        if not self._comm or self._comm.isBusy() or not self._comm.isSdReady():
            message = (
                "No connection to printer, printer storage unavailable or printer busy"
            )
            self._logger.error(message)
            if self._progress_callback:
                self._progress_callback(failed=True)
            raise PrinterFilesUnavailableError(message)

        try:
            tags = kwargs.get("tags", set()) | {"trigger:printer.add_sd_file"}
            remote = self._comm.get_remote_name(
                target, free=True, keep_case=self._files_case_sensitive
            )
            return self._comm.startFileTransfer(
                source,
                target,
                remote=remote,
                special=not valid_file_type(target, "gcode"),
                tags=tags,
            )
        except Exception as exc:
            self._logger.exception("Error while starting file transfer")
            if self._progress_callback:
                self._progress_callback(failed=True)
            raise PrinterFilesError(
                "Error while starting file transfer to printer"
            ) from exc

    def delete_printer_file(self, path, *args, **kwargs):
        if not self._comm or not self._comm.isSdReady():
            raise PrinterFilesUnavailableError(
                "No connection to printer or printer storage unavailable"
            )
        self._comm.deleteSdFile(
            path,
            tags=kwargs.get("tags", set()) | {"trigger:printer.delete_sd_file"},
        )

    def mount_printer_files(self, *args, **kwargs):
        if not self._comm or self._comm.isSdReady():
            raise PrinterFilesUnavailableError(
                "No connection to printer or printer storage unavailable"
            )
        self._comm.initSdCard(
            tags=kwargs.get("tags", set()) | {"trigger:printer.init_sd_card"}
        )

    def unmount_printer_files(self, *args, **kwargs):
        if not self._comm or not self._comm.isSdReady():
            raise PrinterFilesUnavailableError(
                "No connection to printer or printer storage unavailable"
            )
        self._comm.releaseSdCard(
            tags=kwargs.get("tags", set()) | {"trigger:printer.release_sd_card"}
        )

    def refresh_sd_files(self, blocking=False, timeout=10, *args, **kwargs):
        if not self._comm or not self._comm.isSdReady():
            return

        self._comm.refreshSdFiles(
            blocking=blocking,
            timeout=timeout,
            tags=kwargs.get("tags", set()),
        )

    def sanitize_file_name(self, name, *args, **kwargs):
        if not self._comm:
            raise PrinterFilesUnavailableError("No connection to printer")

        return self._comm.get_remote_name(name, keep_case=True)

    def available_file_name(
        self, path: str, name: str, keep_case: bool = False, *args, **kwargs
    ) -> str:
        if not self._comm:
            raise PrinterFilesUnavailableError("No connection to printer")

        return self._comm.get_remote_name(
            name,
            free=True,
            keep_case=keep_case,
        )

    # ~~ comm.MachineComPrintCallback implementation

    def on_comm_log(self, message):
        self.log_lines(message)

    def on_comm_temperature_update(self, tools, bed, chamber, custom=None):
        if custom is None:
            custom = {}

        temperatures = {}
        if tools:
            temperatures.update(
                {f"tool{tool}": copy.deepcopy(data) for tool, data in tools.items()}
            )
        if bed:
            temperatures["bed"] = copy.deepcopy(bed)
        if chamber:
            temperatures["chamber"] = copy.deepcopy(chamber)
        if custom:
            temperatures.update(
                {key: copy.deepcopy(data) for key, data in custom.items()}
            )

        self._listener.on_printer_temperature_update(temperatures)

    def on_comm_position_update(self, position, reason=None):
        self._listener.on_printer_position_changed(position, reason=reason)

    def on_comm_state_change(self, state):
        state = self.STATE_LOOKUP.get(state)

        error_str = None
        if self._comm is not None:
            error_str = self._comm.getErrorString()
            self._port, self._baudrate = self._comm.getConnection()

        self.set_state(state, error=error_str)  # this will call the listener

        if state in {
            ConnectedPrinterState.CLOSED,
            ConnectedPrinterState.CLOSED_WITH_ERROR,
        }:
            if self._comm is not None:
                self._comm = None

            self.firmware_info = None
            self.error_info = None

            super().set_job(None)

    def on_comm_error(self, error, reason, consequence=None, faq=None, logs=None):
        self.error_info = ErrorInformation(
            error=error, reason=reason, consequence=consequence, faq=faq, logs=logs
        )  # this will call the listener

    def on_comm_message(self, message):
        # intentionally disabled - we only use logs now
        pass

    def on_comm_progress(self):
        self._listener.on_printer_job_progress()
        if self._progress_callback:
            self._progress_callback(progress=int(self.job_progress.progress * 100))

    def on_comm_sd_state_change(self, sdReady):
        self._listener.on_printer_files_available(sdReady)

    def on_comm_sd_files(self, files):
        self._listener.on_printer_files_refreshed(files)

    def on_comm_file_selected(self, full_path, size, sd, user=None, data=None):
        if full_path is None:
            job = None
        else:
            storage = FileDestinations.PRINTER if sd else FileDestinations.LOCAL
            path = self._file_manager.path_in_storage(storage, full_path)
            try:
                job = self._file_manager.create_job(storage, path, owner=user)
            except ValueError:
                # file selected by the printer couldn't be found for proper job creation, so let's fall back to this
                if "/" in path:
                    _, name = path.rsplit("/", 1)
                else:
                    name = path
                job = PrintJob(
                    storage=storage, path=path, display=name, size=size, owner=user
                )

        super().set_job(job)
        self._listener.on_printer_job_changed(job, user=user, data=data)

    def on_comm_print_job_started(self, suppress_script=False, user=None):
        self._error_info = None
        self._listener.on_printer_job_started(suppress_script=suppress_script, user=user)

    def on_comm_print_job_done(self, suppress_script=False):
        self._listener.on_printer_job_done(suppress_script=suppress_script)

    def on_comm_print_job_cancelling(self, firmware_error=None, user=None):
        payload = {}
        if firmware_error:
            payload["firmwareError"] = firmware_error
        self._owner.trigger_printjob_event(
            Events.PRINT_CANCELLING, user=user, payload=payload
        )

    def on_comm_print_job_cancelled(self, suppress_script=False, user=None):
        self._listener.on_printer_job_cancelled(
            suppress_script=suppress_script, user=user
        )

    def on_comm_print_job_paused(self, suppress_script=False, user=None):
        self._listener.on_printer_job_paused(suppress_script=suppress_script, user=user)

    def on_comm_print_job_resumed(self, suppress_script=False, user=None):
        self._listener.on_printer_job_resumed(suppress_script=suppress_script, user=user)

    def on_comm_file_transfer_started(
        self, local_filename, remote_filename, filesize, user=None
    ):
        job = UploadJob(
            storage=FileDestinations.PRINTER,
            path=remote_filename,
            display=remote_filename,
            size=filesize,
            owner=user,
        )
        super().set_job(job)
        self._listener.on_printer_files_upload_start(job)
        if self._progress_callback:
            self._progress_callback(progress=0)

    def on_comm_file_transfer_done(
        self, local_filename, remote_filename, elapsed, failed=False
    ):
        self._listener.on_printer_files_upload_done(
            self.current_job, elapsed, failed=failed
        )
        if self._progress_callback:
            if failed:
                self._progress_callback(failed=True)
            else:
                self._progress_callback(done=True)
            self._progress_callback = None
        super().set_job(None)

    def on_comm_file_transfer_failed(self, local_filename, remote_filename, elapsed):
        self.on_comm_file_transfer_done(
            local_filename, remote_filename, elapsed, failed=True
        )

    def on_comm_force_disconnect(self):
        self._listener.on_printer_disconnect()

    def on_comm_record_fileposition(self, origin, name, pos):
        self._listener.on_printer_record_recovery_position(self.current_job, pos)

    def on_comm_firmware_info(self, firmware_name, firmware_data):
        self.firmware_info = FirmwareInformation(
            name=firmware_name, data=firmware_data
        )  # this will call the listener
