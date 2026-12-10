__author__ = "Gina Häußge <osd@foosel.net>"
__license__ = "GNU Affero General Public License http://www.gnu.org/licenses/agpl.html"
__copyright__ = "Copyright (C) 2014 The OctoPrint Project - Released under terms of the AGPLv3 License"

import asyncio
import collections
import io
import logging
import mimetypes
import os
import re
import secrets
import sys
from urllib.parse import urlparse

import tornado
import tornado.escape
import tornado.gen
import tornado.http1connection
import tornado.httpclient
import tornado.httpserver
import tornado.httputil
import tornado.iostream
import tornado.netutil
import tornado.tcpserver
import tornado.util
import tornado.web
from tornado.concurrent import dummy_executor
from tornado.ioloop import IOLoop
from werkzeug.datastructures import MultiDict
from werkzeug.formparser import parse_form_data
from werkzeug.http import parse_options_header
from zipstream.ng import ZIP_DEFLATED, ZipStream

import octoprint.util
import octoprint.util.net


# Tornado 6.5.x needs _chars_are_bytes hack to work around regression, see tornadoweb/tornado#3502
# TODO this will possibly require changes on upgrade to Tornado 6.6!
def header_line_to_dict(header: str) -> tornado.httputil.HTTPHeaders:
    return tornado.httputil.HTTPHeaders.parse(header, _chars_are_bytes=False)


def fix_json_encode():
    """
    This makes tornado.escape.json_encode use octoprint.util.JsonEncoding.encode as fallback in order to allow
    serialization of globally registered types like frozendict and others.
    """

    import json

    from octoprint.util.json import JsonEncoding

    def fixed_json_encode(value):
        return json.dumps(value, default=JsonEncoding.encode, allow_nan=False).replace(
            "</", "<\\/"
        )

    import tornado.escape

    tornado.escape.json_encode = fixed_json_encode


def enable_per_message_deflate_extension():
    """
    This configures tornado.websocket.WebSocketHandler.get_compression_options to support the permessage-deflate extension
    to the websocket protocol, minimizing data bandwidth if clients support the extension as well
    """

    def get_compression_options(self):
        return {"compression_level": 1, "mem_level": 1}

    tornado.websocket.WebSocketHandler.get_compression_options = get_compression_options


def fix_websocket_check_origin():
    """
    This fixes tornado.websocket.WebSocketHandler.check_origin to do the same origin check against the Host
    header case-insensitively, as defined in RFC6454, Section 4, item 5.
    """

    scheme_translation = {"wss": "https", "ws": "http"}

    def patched_check_origin(self, origin):
        def get_check_tuple(urlstring):
            parsed = urlparse(urlstring)
            scheme = scheme_translation.get(parsed.scheme, parsed.scheme)
            return (
                scheme,
                parsed.hostname,
                (
                    parsed.port
                    if parsed.port
                    else 80
                    if scheme == "http"
                    else 443
                    if scheme == "https"
                    else None
                ),
            )

        return get_check_tuple(origin) == get_check_tuple(self.request.full_url())

    import tornado.websocket

    tornado.websocket.WebSocketHandler.check_origin = patched_check_origin


def fix_tornado_xheader_handling():
    """
    This fixes tornado.httpserver._HTTPRequestContext._apply_xheaders to only use "X-Forwarded-For" header
    for rewriting the ``remote_ip`` field, utilizing the set of trusted downstreams, instead of blindly
    trusting ``X-Real-Ip``, and to also fetch the scheme from "X-Forwarded-Proto" if available.
    """

    def patched_apply_xheaders(self, headers: "tornado.httputil.HTTPHeaders") -> None:
        """Rewrite the ``remote_ip`` and ``protocol`` fields."""

        # other than the default implementation, we only use "X-Forwarded-For" here, not "X-Real-Ip"
        ip = octoprint.util.net.get_http_client_ip(
            self.remote_ip, headers.get("X-Forwarded-For"), self.trusted_downstream
        )
        if tornado.netutil.is_valid_ip(ip):
            self.remote_ip = ip

        # also fetch scheme from "X-Forwarded-Proto" if available
        proto_header = headers.get("X-Scheme", headers.get("X-Forwarded-Proto"))
        if proto_header:
            # use only the last proto entry if there is more than one
            proto_header = proto_header.split(",")[-1].strip()
        if proto_header in ("http", "https"):
            self.protocol = proto_header

    import tornado.httpserver

    tornado.httpserver._HTTPRequestContext._apply_xheaders = patched_apply_xheaders


# ~~ More sensible logging


class RequestlessExceptionLoggingMixin(tornado.web.RequestHandler):
    LOG_REQUEST = False

    def log_exception(self, typ, value, tb, *args, **kwargs):
        if isinstance(value, tornado.web.HTTPError):
            if value.log_message:
                format = "%d %s: " + value.log_message
                args = [value.status_code, self._request_summary()] + list(value.args)
                tornado.web.gen_log.warning(format, *args)
        else:
            if self.LOG_REQUEST:
                tornado.web.app_log.error(
                    "Uncaught exception %s\n%r",
                    self._request_summary(),
                    self.request,
                    exc_info=(typ, value, tb),
                )
            else:
                tornado.web.app_log.error(
                    "Uncaught exception %s",
                    self._request_summary(),
                    exc_info=(typ, value, tb),
                )


# ~~ CORS support


class CorsSupportMixin(tornado.web.RequestHandler):
    """
    `tornado.web.RequestHandler <http://tornado.readthedocs.org/en/branch4.0/web.html#request-handlers>`_ mixin that
    makes sure to set CORS headers similarly to the Flask backed API endpoints.
    """

    ENABLE_CORS = False

    def set_default_headers(self):
        origin = self.request.headers.get("Origin")
        if self.request.method != "OPTIONS" and origin and self.ENABLE_CORS:
            self.set_header("Access-Control-Allow-Origin", origin)

    @tornado.gen.coroutine
    def options(self, *args, **kwargs):
        if self.ENABLE_CORS:
            origin = self.request.headers.get("Origin")
            method = self.request.headers.get("Access-Control-Request-Method")

            # Allow the origin which made the XHR
            self.set_header("Access-Control-Allow-Origin", origin)
            # Allow the actual method
            self.set_header("Access-Control-Allow-Methods", method)
            # Allow for 10 seconds
            self.set_header("Access-Control-Max-Age", "10")

            # 'preflight' request contains the non-standard headers the real request will have (like X-Api-Key)
            custom_headers = self.request.headers.get("Access-Control-Request-Headers")
            if custom_headers is not None:
                self.set_header("Access-Control-Allow-Headers", custom_headers)

        self.set_status(204)
        self.finish()


# ~~ WSGI middleware


@tornado.web.stream_request_body
class UploadStorageFallbackHandler(RequestlessExceptionLoggingMixin, CorsSupportMixin):
    """
    A ``RequestHandler`` similar to ``tornado.web.FallbackHandler`` which fetches any files contained in the request bodies
    of content type ``multipart``, stores them in temporary files and supplies the ``fallback`` with the file's ``name``,
    ``content_type``, ``path`` and ``size`` instead via a rewritten body.

    Basically similar to what the nginx upload module does.

    Basic request body example:

    .. code-block:: none

        ------WebKitFormBoundarypYiSUx63abAmhT5C
        Content-Disposition: form-data; name="file"; filename="test.gcode"
        Content-Type: application/octet-stream

        ...
        ------WebKitFormBoundarypYiSUx63abAmhT5C
        Content-Disposition: form-data; name="apikey"

        my_funny_apikey
        ------WebKitFormBoundarypYiSUx63abAmhT5C
        Content-Disposition: form-data; name="select"

        true
        ------WebKitFormBoundarypYiSUx63abAmhT5C--

    That would get turned into:

    .. code-block:: none

        ------WebKitFormBoundarypYiSUx63abAmhT5C
        Content-Disposition: form-data; name="apikey"

        my_funny_apikey
        ------WebKitFormBoundarypYiSUx63abAmhT5C
        Content-Disposition: form-data; name="select"

        true
        ------WebKitFormBoundarypYiSUx63abAmhT5C
        Content-Disposition: form-data; name="file.path"
        Content-Type: text/plain; charset=utf-8

        /tmp/tmpzupkro
        ------WebKitFormBoundarypYiSUx63abAmhT5C
        Content-Disposition: form-data; name="file.name"
        Content-Type: text/plain; charset=utf-8

        test.gcode
        ------WebKitFormBoundarypYiSUx63abAmhT5C
        Content-Disposition: form-data; name="file.content_type"
        Content-Type: text/plain; charset=utf-8

        application/octet-stream
        ------WebKitFormBoundarypYiSUx63abAmhT5C
        Content-Disposition: form-data; name="file.size"
        Content-Type: text/plain; charset=utf-8

        349182
        ------WebKitFormBoundarypYiSUx63abAmhT5C--

    The underlying application can then access the contained files via their respective paths and just move them
    where necessary.
    """

    BODY_METHODS = ("POST", "PATCH", "PUT")
    """The request methods that may contain a request body."""

    MAX_PARTS = 100  # Flask's MAX_FORM_PARTS is larger to allow for one file part being turned into 3-4 new parts
    """Max number of parts supported in a multipart request"""

    MAX_PART_HEADER_SIZE = 5 * 1024  # 5KB
    """Max size for a part header in a multipart request"""

    MAX_PART_SIZE = 500 * 1024  # 500KB, aligned with Flask's MAX_FORM_MEMORY_SIZE
    """Max size for non-file multipart parts in multipart requests"""

    def initialize(
        self,
        fallback,
        file_prefix="tmp",
        file_suffix="",
        path=None,
        suffixes=None,
        max_part_header_size=None,
        max_part_size=None,
    ):
        if not suffixes:
            suffixes = {}

        self._fallback = fallback
        self._file_prefix = file_prefix
        self._file_suffix = file_suffix
        self._path = path

        self._max_part_header_size = self.MAX_PART_HEADER_SIZE
        if max_part_header_size:
            self._max_part_header_size = max_part_header_size

        self._max_part_size = self.MAX_PART_SIZE
        if max_part_size:
            self._max_part_size = max_part_size

        self._suffixes = {key: key for key in ("name", "path", "content_type", "size")}
        for suffix_type, suffix in suffixes.items():
            if suffix_type in self._suffixes and suffix is not None:
                self._suffixes[suffix_type] = suffix

        # multipart boundary
        self._multipart_boundary = None

        # count of multipart parts
        self._multipart_count = 0

        # Parts, files and values will be stored here
        self._parts = MultiDict()
        self._files = []

        # Part currently being processed
        self._current_part = None

        # content type of request body
        self._content_type = None
        self._content_type_attrs = {}

        # bytes left to read according to content_length of request body
        self._bytes_left = 0

        # buffer needed for identifying form data parts
        self._buffer = bytearray()

        # buffer for new body
        self._new_body = bytearray()

        # new multipart boundary
        self._new_multipart_boundary = None

        # logger
        self._logger = logging.getLogger(__name__)

    def prepare(self):
        """
        Prepares the processing of the request. If it's a request that may contain a request body (as defined in
        :attr:`UploadStorageFallbackHandler.BODY_METHODS`) prepares the multipart parsing if content type fits. If it's a
        body-less request, just calls the ``fallback`` with an empty body and finishes the request.
        """
        content_type_header = self.request.headers.get("Content-Type", None)
        if content_type_header:
            self._content_type, self._content_type_attrs = parse_options_header(
                content_type_header
            )
            self._content_type = self._content_type.lower()

        self._deny_reserved_fields()  # block even unhandled requests with reserved fields

        if self.request.method in UploadStorageFallbackHandler.BODY_METHODS:
            self._bytes_left = self.request.headers.get("Content-Length", 0)

            # request might contain a body
            if self.is_multipart():
                if not self._bytes_left:
                    # we don't support requests without a content-length
                    raise tornado.web.HTTPError(
                        411, log_message="No Content-Length supplied"
                    )

                # extract the multipart boundary
                self._multipart_boundary = tornado.escape.utf8(
                    self._content_type_attrs.get("boundary")
                )
                if not self._multipart_boundary:
                    # RFC2046 section 5.1 (as referred to from RFC 7578) defines the boundary
                    # parameter as mandatory for multipart requests:
                    #
                    #     The only mandatory global parameter for the "multipart" media type is
                    #     the boundary parameter, which consists of 1 to 70 characters [...]
                    #
                    # So no boundary? 400 Bad Request
                    raise tornado.web.HTTPError(
                        400, log_message="No multipart boundary supplied"
                    )

                token = secrets.token_hex(16)
                self._new_multipart_boundary = tornado.escape.utf8(
                    "MultiPartBoundary-" + token
                )
                assert len(self._new_multipart_boundary) <= 70
        else:
            self._fallback(self.request, b"")
            self._finished = True
            self.on_finish()

    def data_received(self, chunk):
        """
        Called by Tornado on receiving a chunk of the request body. If request is a multipart request, takes care of
        processing the multipart data structure via :func:`_process_multipart_data`. If not, just adds the chunk to
        internal in-memory buffer.

        :param chunk: chunk of data received from Tornado
        """

        try:
            self._buffer += chunk
            if self.is_multipart():
                self._process_multipart_data()
        except tornado.web.HTTPError as exc:
            self.log_exception(*sys.exc_info())
            self.send_error(exc.status_code, reason=exc.reason)
        except Exception:
            self.log_exception(*sys.exc_info())
            self.send_error(500)

    def is_multipart(self):
        """Checks whether this request is a ``multipart`` request"""
        return self._content_type == "multipart/form-data"

    def _process_multipart_data(self):
        """
        Processes the current buffer, parsing it for multipart definitions and calling the appropriate methods.
        """

        data = self._buffer

        CRLF_LEN = 2

        # check for boundary
        delimiter = b"--%s" % self._multipart_boundary
        delimiter_loc = data.find(delimiter)
        delimiter_len = len(delimiter)
        end_of_header = -1
        if delimiter_loc != -1:
            # found the delimiter in the currently available data
            delimiter_data_end = 0 if delimiter_loc == 0 else delimiter_loc - CRLF_LEN
            data, self._buffer = data[0:delimiter_data_end], data[delimiter_loc:]
            end_of_header = self._buffer.find(b"\r\n\r\n")  # double CRLF in buffer
        else:
            # make sure any boundary (with single or double ==) contained at the end of chunk does not get
            # truncated by this processing round => save it to the buffer for next round
            endlen = len(self._multipart_boundary) + CRLF_LEN * 2
            data, self._buffer = data[0:-endlen], data[-endlen:]

        # check for part header size limit
        if (
            delimiter_loc != -1  # part header start found
            and (
                (
                    end_of_header == -1 and len(self._buffer) > self._max_part_header_size
                )  # no end of part header found & buffer too big
                or (
                    end_of_header > self._max_part_header_size
                )  # end of part header found in buffer, but size too big
            )
        ):
            # if the buffer has grown beyond our max size, that means the part header didn't
            # end within this size and it's time to give up to avoid GHSA-5m55-48wq-2q7j
            raise tornado.web.HTTPError(
                400,
                log_message="invalid multipart/form-data: part header larger than limit",
            )

        # stream data to part handler
        if data and self._current_part:
            self._on_part_data(self._current_part, data)

        if end_of_header >= 0:
            self._on_part_header(self._buffer[delimiter_len + CRLF_LEN : end_of_header])
            self._buffer = self._buffer[end_of_header + CRLF_LEN * 2 :]

        if delimiter_loc != -1 and self._buffer.strip() == delimiter + b"--":
            # we saw the last boundary and are at the end of our request
            if self._current_part:
                self._on_part_finish(self._current_part)
                self._current_part = None
            self._buffer = bytearray()
            self._on_request_body_finish()

    def _on_part_header(self, header):
        """
        Called for a new multipart header, takes care of parsing the header and calling :func:`_on_part` with the
        relevant data, setting the current part in the process.

        :param header: header to parse
        """

        # close any open parts
        if self._current_part:
            self._on_part_finish(self._current_part)
            self._current_part = None

        # check for max part count
        self._multipart_count += 1
        if self._multipart_count > self.MAX_PARTS:
            raise tornado.web.HTTPError(  # noqa: B904
                400,
                log_message="invalid multipart/form-data: too many parts",
            )

        header_check = header.find(self._multipart_boundary)
        if header_check != -1:
            self._logger.warning(
                "Header still contained multipart boundary, stripping it..."
            )
            header = header[header_check:]

        # convert to dict
        try:
            header_str = header.decode("utf-8")
        except UnicodeDecodeError:
            try:
                header_str = header.decode("iso-8859-1")
            except Exception:
                # looks like we couldn't decode something here neither as UTF-8 nor ISO-8859-1
                raise tornado.web.HTTPError(  # noqa: B904
                    400,
                    log_message="invalid multipart/form-data: could not decode multipart headers in request, neither UTF-8 nor ISO-8859-1",
                )

        header = header_line_to_dict(header_str)
        disp_header = header.get("Content-Disposition", "")
        disposition, disp_params = _parse_header(disp_header, strip_quotes=False)

        if disposition != "form-data":
            self._logger.warning(
                "Got a multipart header without form-data content disposition, ignoring that one"
            )
            return
        if not disp_params.get("name"):
            self._logger.warning("Got a multipart header without name, ignoring that one")
            return

        filename = disp_params.get("filename*", None)  # RFC 5987 header present?
        if filename is not None:
            try:
                filename = _extended_header_value(filename)
                if "\r" in filename or "\n" in filename:
                    raise tornado.web.HTTPError(
                        400,
                        log_message="invalid multipart/form-data: extended filename* value contains newlines",
                    )
            except tornado.web.HTTPError:
                # contains newlines
                raise
            except Exception:
                # parse error, this is not RFC 5987 compliant
                raise tornado.web.HTTPError(  # noqa: B904
                    400,
                    log_message="invalid multipart/form-data: extended filename* value is not RFC 5987 compliant",
                )
        else:
            # no filename* header, just strip quotes from filename header then and be done
            filename = _strip_value_quotes(disp_params.get("filename", None))

        self._current_part = self._on_part_start(
            _strip_value_quotes(disp_params["name"]),
            header.get("Content-Type", None),
            filename=filename,
        )

    def _on_part_start(self, name, content_type, filename=None):
        """
        Called for new parts in the multipart stream. If ``filename`` is given creates new ``file`` part (which leads
        to storage of the data as temporary file on disk), if not creates a new ``data`` part (which stores
        incoming data in memory).

        Structure of ``file`` parts:

        * ``name``: name of the part
        * ``filename``: filename associated with the part
        * ``path``: path to the temporary file storing the file's data
        * ``content_type``: content type of the part
        * ``file``: file handle for the temporary file (mode "wb", not deleted on close, will be deleted however after
          handling of the request has finished in :func:`_handle_method`)

        Structure of ``data`` parts:

        * ``name``: name of the part
        * ``content_type``: content type of the part
        * ``data``: byte chunks of the part (initialized to an empty list)

        :param name: name of the part
        :param content_type: content type of the part
        :param filename: filename associated with the part.
        :return: dict describing the new part
        """
        if filename is not None:
            # this is a file
            import tempfile

            handle = tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=self._file_prefix,
                suffix=self._file_suffix,
                dir=self._path,
                delete=False,
            )
            return {
                "name": tornado.escape.utf8(name),
                "filename": tornado.escape.utf8(filename),
                "path": tornado.escape.utf8(handle.name),
                "content_type": tornado.escape.utf8(content_type),
                "file": handle,
            }

        else:
            return {
                "name": tornado.escape.utf8(name),
                "content_type": tornado.escape.utf8(content_type),
                "data": [],
                "size": 0,
            }

    def _on_part_data(self, part, data):
        """
        Called when new bytes are received for the given ``part``, takes care of writing them to their storage.

        :param part: part for which data was received
        :param data: data chunk which was received
        """
        if "file" in part:
            part["file"].write(data)
        else:
            part["size"] += len(data)
            if part["size"] > self._max_part_size:
                # see GHSA-5m55-48wq-2q7j
                raise tornado.web.HTTPError(400, "non-file part larger than limit")
            part["data"].append(data)

    def _on_part_finish(self, part):
        """
        Called when a part gets closed, takes care of storing the finished part in the internal parts storage and for
        ``file`` parts closing the temporary file and storing the part in the internal files storage.

        :param part: part which was closed
        """

        def finish_file():
            if "file" not in part:
                return
            part["file"].close()
            del part["file"]

        name = part["name"]
        self._parts.add(name, part)
        if "file" in part:
            self._files.append(part["path"])
            finish_file()

    def _on_request_body_finish(self):
        """
        Called when the request body has been read completely. Takes care of creating the replacement body out of the
        logged parts, turning ``file`` parts into new ``data`` parts.
        """

        self._new_body = bytearray()
        for name, part in self._parts.items(multi=True):
            if "filename" in part:
                # add form fields for filename, path, size and content_type for all files contained in the request
                if "path" not in part:
                    continue

                parameters = {
                    "name": part["filename"],
                    "path": part["path"],
                    "size": str(os.stat(part["path"]).st_size),
                }
                if "content_type" in part:
                    parameters["content_type"] = part["content_type"]

                fields = {
                    self._suffixes[key]: value for (key, value) in parameters.items()
                }
                for n, p in fields.items():
                    if n is None or p is None:
                        continue
                    key = name + b"." + octoprint.util.to_bytes(n)
                    self._new_body += b"--%s\r\n" % self._new_multipart_boundary
                    self._new_body += (
                        b"Content-Disposition: form-data; name=%s\r\n"
                        % _add_value_quotes(key)
                    )
                    self._new_body += b"Content-Type: text/plain; charset=utf-8\r\n"
                    self._new_body += b"\r\n"
                    self._new_body += octoprint.util.to_bytes(p)
                    self._new_body += b"\r\n"
            elif "data" in part:
                self._new_body += b"--%s\r\n" % self._new_multipart_boundary
                value = b"".join(part["data"])
                self._new_body += (
                    b"Content-Disposition: form-data; name=%s\r\n"
                    % _add_value_quotes(name)
                )
                if "content_type" in part and part["content_type"] is not None:
                    self._new_body += b"Content-Type: %s\r\n" % part["content_type"]
                self._new_body += b"\r\n"
                self._new_body += value
                self._new_body += b"\r\n"
        self._new_body += b"--%s--\r\n" % self._new_multipart_boundary

        _validate_multipart_body(
            self._new_body,
            self._new_multipart_boundary,
            self._parts,
            self._suffixes,
            path=self._path,
        )

    async def _handle_method(self, *args, **kwargs):
        """
        Takes care of defining the new request body if necessary and forwarding
        the current request and changed body to the ``fallback``.
        """

        # determine which body to supply
        body = b""
        if self.is_multipart():
            # make sure we really processed all data in the buffer
            buffer_len = len(self._buffer)
            while buffer_len:
                self._logger.debug("waiting for buffer to empty...")
                self._process_multipart_data()

                if len(self._buffer) == buffer_len:
                    # no change between iterations, something fishy is going on, abort, abort!
                    raise tornado.web.HTTPError(
                        400,
                        log_message="invalid multipart/form-data: no final boundary found",
                    )
                buffer_len = len(self._buffer)

            # use rewritten body
            body = bytes(self._new_body)

            # and change boundary
            self.request.headers["Content-Type"] = (
                f'multipart/form-data; boundary="{self._new_multipart_boundary.decode()}"'
            )

        elif self.request.method in UploadStorageFallbackHandler.BODY_METHODS:
            # directly use data from buffer
            body = bytes(self._buffer)

        self._deny_reserved_fields(
            body
        )  # second check here, since now we have the multipart data

        self.request.headers["Content-Length"] = str(len(body))

        try:
            # call the configured fallback with request and body to use
            result = self._fallback(self.request, body)
            if result is not None:
                await result
        finally:
            self._finished = True
            self.on_finish()

    def on_finish(self):
        self._cleanup_files()

    def _cleanup_files(self):
        """
        Removes all temporary files created by this handler.
        """
        for f in self._files:
            octoprint.util.silent_remove(f)

    def _deny_reserved_fields(self, body: bytes | None = None):
        # reject client supplied fields matching our internal suffixes, they can't be trusted
        if body is None:
            body = bytes(self._buffer)
        if self._has_reserved_field(body):
            raise tornado.web.HTTPError(
                400, log_message="request contains a reserved field name"
            )

    def _has_reserved_field(self, body: bytes):
        """Checks whether the request carries a field matching one of our internal suffixes."""
        keys = list(self.request.query_arguments.keys())
        if self.is_multipart():
            keys += list(self._parts.keys())
        elif self._content_type:
            arguments = {}
            files = {}
            try:
                tornado.httputil.parse_body_arguments(
                    self._content_type, body, arguments, files
                )
            except Exception:
                pass
            keys += list(arguments.keys())
        suffixes = tuple(
            b"." + octoprint.util.to_bytes(suffix) for suffix in self._suffixes.values()
        )
        return any(octoprint.util.to_bytes(key).endswith(suffixes) for key in keys)

    # make all http methods trigger _handle_method
    get = _handle_method
    post = _handle_method
    put = _handle_method
    patch = _handle_method
    delete = _handle_method
    head = _handle_method
    options = _handle_method


def _parse_header(line, strip_quotes=True):
    parts = tornado.httputil._parseparam(";" + line)
    key = next(parts)
    pdict = {}
    for p in parts:
        i = p.find("=")
        if i >= 0:
            name = p[:i].strip().lower()
            value = p[i + 1 :].strip()
            if strip_quotes:
                value = _strip_value_quotes(value)
            pdict[name] = value
    return key, pdict


def _strip_value_quotes(value: str) -> str:
    if not value:
        return value

    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1]
        value = value.replace("\\\\", "\\").replace('\\"', '"')

    return value


def _add_value_quotes(value: bytes) -> bytes:
    if not value:
        return value

    return b'"' + value.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"'


def _extended_header_value(value):
    if not value:
        return value

    if value.lower().startswith("iso-8859-1'") or value.lower().startswith("utf-8'"):
        # RFC 5987 section 3.2
        from urllib.parse import unquote

        encoding, _, value = value.split("'", 2)
        return unquote(value, encoding=encoding)
    else:
        # no encoding provided, strip potentially present quotes and call it a day
        return octoprint.util.to_unicode(_strip_value_quotes(value), encoding="utf-8")


def _validate_multipart_body(
    body: bytearray,
    boundary: bytes,
    parts: MultiDict,
    suffixes: dict[str, str],
    path: str | None = None,
) -> None:
    if path:
        path = octoprint.util.to_bytes(os.path.abspath(path) + "/")

    environ = {
        "wsgi.input": io.BytesIO(body),
        "CONTENT_LENGTH": str(len(body)),
        "CONTENT_TYPE": "multipart/form-data; boundary=" + boundary.decode(),
        "REQUEST_METHOD": "POST",
    }
    try:
        _, form, files = parse_form_data(environ)

        expected_form_fields = []
        for name, part in parts.items(multi=True):
            if "filename" in part:
                if "path" not in part:
                    continue

                parameters = ["name", "path", "size"]
                if part.get("content_type"):
                    parameters.append("content_type")
                for p in parameters:
                    suffix = suffixes.get(p)
                    expected_form_fields.append(name.decode() + "." + suffix)

                filepath = os.path.abspath(part.get("path"))
                if path and filepath and not filepath.startswith(path):
                    raise ValueError("path outside temporary upload folder")

            elif "data" in part:
                expected_form_fields.append(name.decode())

        actual = [k for k, _ in form.items(multi=True)]

        if collections.Counter(actual) != collections.Counter(expected_form_fields):
            raise ValueError("form fields not as expected")

        if files:
            raise ValueError("files not empty")

    except Exception as exc:
        logging.getLogger(__name__).exception("Error while validating multipart body")
        raise tornado.web.HTTPError(
            400, "new body generated based on client input was invalid"
        ) from exc


class WsgiInputContainer:
    """
    A WSGI container for use with Tornado that allows supplying the request body to be used for ``wsgi.input`` in the
    generated WSGI environment upon call.

    A ``RequestHandler`` can thus provide the WSGI application with a stream for the request body, or a modified body.

    Example usage:

    .. code-block:: python

       wsgi_app = octoprint.server.util.WsgiInputContainer(octoprint_app)
       application = tornado.web.Application([
           (r".*", UploadStorageFallbackHandler, dict(fallback=wsgi_app),
       ])

    The implementation logic is basically the same as ``tornado.wsgi.WSGIContainer`` but the ``__call__`` and ``environ``
    methods have been adjusted to allow for an optionally supplied ``body`` argument which is then used for ``wsgi.input``.

    Additionally, some headers can be added or removed from the response by supplying ``forced_headers`` and
    ``removed_headers`` arguments. ``forced_headers`` will be added to the response, ``removed_headers`` will be removed.
    """

    def __init__(
        self,
        wsgi_application,
        executor=None,
        headers=None,
        forced_headers=None,
        removed_headers=None,
    ):
        self.wsgi_application = wsgi_application
        self.executor = dummy_executor if executor is None else executor

        if headers is None:
            headers = {}
        if forced_headers is None:
            forced_headers = {}
        if removed_headers is None:
            removed_headers = []

        self.headers = headers
        self.forced_headers = forced_headers
        self.removed_headers = removed_headers

    def __call__(self, request, body=None):
        future = tornado.concurrent.Future()
        IOLoop.current().spawn_callback(
            self.handle_request, request, body=body, future=future
        )
        return future

    async def handle_request(self, request, body=None, future=None):
        """
        Wraps the call against the WSGI app, deriving the WSGI environment from the supplied Tornado ``HTTPServerRequest``.

        :param request: the ``tornado.httpserver.HTTPServerRequest`` to derive the WSGI environment from
        :param body: an optional body  to use as ``wsgi.input`` instead of ``request.body``, can be a string or a stream
        :param future: a future to complete after the request has been handled
        """

        data = {}
        response = []

        def start_response(status, response_headers, exc_info=None):
            data["status"] = status
            data["headers"] = response_headers
            return response.append

        try:
            loop = IOLoop.current()
            app_response = await loop.run_in_executor(
                self.executor,
                self.wsgi_application,
                self.environ(request, body),
                start_response,
            )
            try:
                app_response_iter = iter(app_response)

                def next_chunk():
                    try:
                        return next(app_response_iter)
                    except StopIteration:
                        return None

                while True:
                    chunk = await loop.run_in_executor(self.executor, next_chunk)
                    if chunk is None:
                        break
                    response.append(chunk)
            finally:
                if hasattr(app_response, "close"):
                    app_response.close()
            body = b"".join(response)
            if not data:
                raise Exception("WSGI app did not call start_response")

            status_code_str, _, reason = data["status"].partition(" ")
            status_code = int(status_code_str)
            headers = data["headers"]
            header_set = {k.lower() for (k, v) in headers}
            body = tornado.escape.utf8(body)
            if status_code != 304:
                if "content-length" not in header_set:
                    headers.append(("Content-Length", str(len(body))))
                if "content-type" not in header_set:
                    headers.append(("Content-Type", "text/html; charset=UTF-8"))

            header_set = {k.lower() for (k, v) in headers}
            for header, value in self.headers.items():
                if header.lower() not in header_set:
                    headers.append((header, value))
            for header, value in self.forced_headers.items():
                headers.append((header, value))
            headers = [
                (header, value)
                for header, value in headers
                if header.lower() not in self.removed_headers
            ]

            start_line = tornado.httputil.ResponseStartLine(
                "HTTP/1.1", status_code, reason
            )
            header_obj = tornado.httputil.HTTPHeaders()
            for key, value in headers:
                header_obj.add(key, value)
            assert request.connection is not None
            request.connection.write_headers(start_line, header_obj, chunk=body)
            request.connection.finish()
            self._log(status_code, request)

        except Exception:
            logging.getLogger(__name__).exception("Exception in WSGI application")

        finally:
            if future is not None:
                future.set_result(None)

    @staticmethod
    def environ(request, body=None):
        """
        Converts a ``tornado.httputil.HTTPServerRequest`` to a WSGI environment.

        An optional ``body`` to be used for populating ``wsgi.input`` can be supplied (either a string or a stream). If not
        supplied, ``request.body`` will be wrapped into a ``io.BytesIO`` stream and used instead.

        :param request: the ``tornado.httpserver.HTTPServerRequest`` to derive the WSGI environment from
        :param body: an optional body  to use as ``wsgi.input`` instead of ``request.body``, can be a string or a stream
        """
        import io

        from tornado.wsgi import to_wsgi_str

        # determine the request_body to supply as wsgi.input
        if body is not None:
            if isinstance(body, (bytes, str)):
                request_body = io.BytesIO(tornado.escape.utf8(body))
            else:
                request_body = body
        else:
            request_body = io.BytesIO(tornado.escape.utf8(request.body))

        hostport = request.host.split(":")
        if len(hostport) == 2:
            host = hostport[0]
            port = int(hostport[1])
        else:
            host = request.host
            port = 443 if request.protocol == "https" else 80
        environ = {
            "REQUEST_METHOD": request.method,
            "SCRIPT_NAME": "",
            "PATH_INFO": to_wsgi_str(
                tornado.escape.url_unescape(request.path, encoding=None, plus=False)
            ),
            "QUERY_STRING": request.query,
            "REMOTE_ADDR": request.remote_ip,
            "ORIG_REMOTE_ADDR": request.connection.context._orig_remote_ip,
            "SERVER_NAME": host,
            "SERVER_PORT": str(port),
            "SERVER_PROTOCOL": request.version,
            "wsgi.version": (1, 0),
            "wsgi.url_scheme": request.protocol,
            "wsgi.input": request_body,
            "wsgi.errors": sys.stderr,
            "wsgi.multithread": False,
            "wsgi.multiprocess": True,
            "wsgi.run_once": False,
        }
        if "Content-Type" in request.headers:
            environ["CONTENT_TYPE"] = request.headers.pop("Content-Type")
        if "Content-Length" in request.headers:
            environ["CONTENT_LENGTH"] = request.headers.pop("Content-Length")

        # remove transfer encoding header if chunked, otherwise flask wsgi entrypoint makes input empty
        if (
            "Transfer-Encoding" in request.headers
            and request.headers.get("Transfer-Encoding") == "chunked"
        ):
            request.headers.pop("Transfer-Encoding")

        for key, value in request.headers.items():
            environ["HTTP_" + key.replace("-", "_").upper()] = value
        return environ

    def _log(self, status_code, request):
        access_log = logging.getLogger("tornado.access")

        if status_code < 400:
            log_method = access_log.info
        elif status_code < 500:
            log_method = access_log.warning
        else:
            log_method = access_log.error
        request_time = 1000 * request.request_time()
        summary = request.method + " " + request.uri + " (" + request.remote_ip + ")"
        log_method("%d %s %.2fms", status_code, summary, request_time)


# ~~ customized HTTP1Connection implementation


class CustomHTTPServer(tornado.httpserver.HTTPServer):
    """
    Custom implementation of ``tornado.httpserver.HTTPServer`` that allows defining max body sizes depending on path and
    method.

    The implementation is mostly taken from ``tornado.httpserver.HTTPServer``, the only difference is the creation
    of a ``CustomHTTP1ConnectionParameters`` instance instead of ``tornado.http1connection.HTTP1ConnectionParameters``
    which is supplied with the two new constructor arguments ``max_body_sizes`` and ``max_default_body_size`` and the
    creation of a ``CustomHTTP1ServerConnection`` instead of a ``tornado.http1connection.HTTP1ServerConnection`` upon
    connection by a client.

    ``max_body_sizes`` is expected to be an iterable containing tuples of the form (method, path regex, maximum body size),
    with method and path regex having to match in order for maximum body size to take affect.

    ``default_max_body_size`` is the default maximum body size to apply if no specific one from ``max_body_sizes`` matches.
    """

    def __init__(self, *args, **kwargs):
        pass

    def initialize(self, *args, **kwargs):
        default_max_body_size = kwargs.pop("default_max_body_size", None)
        max_body_sizes = kwargs.pop("max_body_sizes", None)

        tornado.httpserver.HTTPServer.initialize(self, *args, **kwargs)

        additional = {
            "default_max_body_size": default_max_body_size,
            "max_body_sizes": max_body_sizes,
        }
        self.conn_params = CustomHTTP1ConnectionParameters.from_stock_params(
            self.conn_params, **additional
        )

    def handle_stream(self, stream, address):
        context = tornado.httpserver._HTTPRequestContext(
            stream, address, self.protocol, self.trusted_downstream
        )
        conn = CustomHTTP1ServerConnection(stream, self.conn_params, context)
        self._connections.add(conn)
        conn.start_serving(self)


class CustomHTTP1ServerConnection(tornado.http1connection.HTTP1ServerConnection):
    """
    A custom implementation of ``tornado.http1connection.HTTP1ServerConnection`` which utilizes a ``CustomHTTP1Connection``
    instead of a ``tornado.http1connection.HTTP1Connection`` in ``_server_request_loop``. The implementation logic is
    otherwise the same as ``tornado.http1connection.HTTP1ServerConnection``.
    """

    async def _server_request_loop(self, delegate):
        try:
            while True:
                conn = CustomHTTP1Connection(
                    self.stream, False, self.params, self.context
                )
                request_delegate = delegate.start_request(self, conn)
                try:
                    ret = await conn.read_response(request_delegate)
                except (
                    tornado.iostream.StreamClosedError,
                    tornado.iostream.UnsatisfiableReadError,
                    asyncio.CancelledError,
                ):
                    return
                except tornado.http1connection._QuietException:
                    # This exception was already logged.
                    conn.close()
                    return
                except Exception:
                    tornado.http1connection.gen_log.error(
                        "Uncaught exception", exc_info=True
                    )
                    conn.close()
                    return
                if not ret:
                    return
                await asyncio.sleep(0)
        finally:
            delegate.on_close(self)


class CustomHTTP1Connection(tornado.http1connection.HTTP1Connection):
    """
    A custom implementation of ``tornado.http1connection.HTTP1Connection`` which upon checking the ``Content-Length`` of
    the request against the configured maximum utilizes ``max_body_sizes`` and ``default_max_body_size`` as a fallback.
    """

    def __init__(self, stream, is_client, params=None, context=None):
        if params is None:
            params = CustomHTTP1ConnectionParameters()

        tornado.http1connection.HTTP1Connection.__init__(
            self, stream, is_client, params=params, context=context
        )

        import re

        self._max_body_sizes = [
            (x[0], re.compile(x[1]), x[2]) for x in self.params.max_body_sizes or []
        ]
        self._default_max_body_size = (
            self.params.default_max_body_size or self.stream.max_buffer_size
        )

    def _read_body(self, code, headers, delegate):
        """
        Basically the same as ``tornado.http1connection.HTTP1Connection._read_body``, but determines the maximum
        content length individually for the request (utilizing ``._get_max_content_length``).

        If the individual max content length is 0 or smaller no content length is checked. If the content length of the
        current request exceeds the individual max content length, the request processing is aborted and an
        ``HTTPInputError`` is raised.
        """
        if "Content-Length" in headers:
            if "Transfer-Encoding" in headers:
                # Response cannot contain both Content-Length and
                # Transfer-Encoding headers.
                # http://tools.ietf.org/html/rfc7230#section-3.3.3
                raise tornado.httputil.HTTPInputError(
                    "Response with both Transfer-Encoding and Content-Length"
                )
            if "," in headers["Content-Length"]:
                # Proxies sometimes cause Content-Length headers to get
                # duplicated.  If all the values are identical then we can
                # use them but if they differ it's an error.
                pieces = re.split(r",\s*", headers["Content-Length"])
                if any(i != pieces[0] for i in pieces):
                    raise tornado.httputil.HTTPInputError(
                        "Multiple unequal Content-Lengths: %r" % headers["Content-Length"]
                    )
                headers["Content-Length"] = pieces[0]

            try:
                content_length = int(headers["Content-Length"])
            except ValueError:
                # Handles non-integer Content-Length value.
                raise tornado.httputil.HTTPInputError(
                    "Only integer Content-Length is allowed: %s"
                    % headers["Content-Length"]
                ) from None

            max_content_length = self._get_max_content_length(
                self._request_start_line.method, self._request_start_line.path
            )
            if (
                max_content_length is not None
                and 0 <= max_content_length < content_length
            ):
                raise tornado.httputil.HTTPInputError("Content-Length too long")
        else:
            content_length = None

        if code == 204:
            # This response code is not allowed to have a non-empty body,
            # and has an implicit length of zero instead of read-until-close.
            # http://www.w3.org/Protocols/rfc2616/rfc2616-sec4.html#sec4.3
            if "Transfer-Encoding" in headers or content_length not in (None, 0):
                raise tornado.httputil.HTTPInputError(
                    "Response with code %d should not have body" % code
                )
            content_length = 0

        if content_length is not None:
            return self._read_fixed_body(content_length, delegate)
        if headers.get("Transfer-Encoding") == "chunked":
            return self._read_chunked_body(delegate)
        if self.is_client:
            return self._read_body_until_close(delegate)
        return None

    def _get_max_content_length(self, method, path):
        """
        Gets the max content length for the given method and path. Checks whether method and path match against any
        of the specific maximum content lengths supplied in ``max_body_sizes`` and returns that as the maximum content
        length if available, otherwise returns ``default_max_body_size``.

        :param method: method of the request to match against
        :param path: path of the request to match against
        :return: determine maximum content length to apply to this request, max return 0 for unlimited allowed content
                 length
        """

        for m, p, s in self._max_body_sizes:
            if method == m and p.match(path):
                return s
        return self._default_max_body_size


class CustomHTTP1ConnectionParameters(tornado.http1connection.HTTP1ConnectionParameters):
    """
    An implementation of ``tornado.http1connection.HTTP1ConnectionParameters`` that adds two new parameters
    ``max_body_sizes`` and ``default_max_body_size``.

    For a description of these please see the documentation of ``CustomHTTPServer`` above.
    """

    def __init__(self, *args, **kwargs):
        max_body_sizes = kwargs.pop("max_body_sizes", [])
        default_max_body_size = kwargs.pop("default_max_body_size", None)

        tornado.http1connection.HTTP1ConnectionParameters.__init__(self, *args, **kwargs)

        self.max_body_sizes = max_body_sizes
        self.default_max_body_size = default_max_body_size

    @classmethod
    def from_stock_params(cls, other, **additional):
        kwargs = dict(other.__dict__)
        for key, value in additional.items():
            kwargs[key] = value
        return cls(**kwargs)


# ~~ customized large response handler


class LargeResponseHandler(
    RequestlessExceptionLoggingMixin, CorsSupportMixin, tornado.web.StaticFileHandler
):
    """
    Customized `tornado.web.StaticFileHandler <http://tornado.readthedocs.org/en/branch4.0/web.html#tornado.web.StaticFileHandler>`_
    that allows delivery of the requested resource as attachment and access and request path validation through
    optional callbacks. Note that access validation takes place before path validation.

    Keyword Arguments:
       path (str): The system path from which to serve files (this will be forwarded to the ``initialize`` method of
           :class:``~tornado.web.StaticFileHandler``)
       default_filename (str): The default filename to serve if none is explicitly specified and the request references
           a subdirectory of the served path (this will be forwarded to the ``initialize`` method of
           :class:``~tornado.web.StaticFileHandler`` as the ``default_filename`` keyword parameter). Defaults to ``None``.
       as_attachment (bool): Whether to serve requested files with ``Content-Disposition: attachment`` header (``True``)
           or not. Defaults to ``False``.
       allow_client_caching (bool): Whether to allow the client to cache (by not setting any ``Cache-Control`` or
           ``Expires`` headers on the response) or not.
       access_validation (function): Callback to call in the ``get`` method to validate access to the resource. Will
           be called with ``self.request`` as parameter which contains the full tornado request object. Should raise
           a ``tornado.web.HTTPError`` if access is not allowed in which case the request will not be further processed.
           Defaults to ``None`` and hence no access validation being performed.
       path_validation (function): Callback to call in the ``get`` method to validate the requested path. Will be called
           with the requested path as parameter. Should raise a ``tornado.web.HTTPError`` (e.g. an 404) if the requested
           path does not pass validation in which case the request will not be further processed.
           Defaults to ``None`` and hence no path validation being performed.
       etag_generator (function): Callback to call for generating the value of the ETag response header. Will be
           called with the response handler as parameter. May return ``None`` to prevent the ETag response header
           from being set. If not provided the last modified time of the file in question will be used as returned
           by ``get_content_version``.
       name_generator (function): Callback to call for generating the value of the attachment file name header. Will be
           called with the requested path as parameter.
       mime_type_guesser (function): Callback to guess the mime type to use for the content type encoding of the
           response. Will be called with the requested path on disk as parameter.
       is_pre_compressed (bool): if the file is expected to be pre-compressed, i.e, if there is a file in the same
           directory with the same name, but with '.gz' appended and gzip-encoded
    """

    def initialize(
        self,
        path,
        default_filename=None,
        as_attachment=False,
        allow_client_caching=True,
        access_validation=None,
        path_validation=None,
        etag_generator=None,
        name_generator=None,
        mime_type_guesser=None,
        is_pre_compressed=False,
        stream_body=False,
    ):
        tornado.web.StaticFileHandler.initialize(
            self, os.path.abspath(path), default_filename
        )
        self._as_attachment = as_attachment
        self._allow_client_caching = allow_client_caching
        self._access_validation = access_validation
        self._path_validation = path_validation
        self._etag_generator = etag_generator
        self._name_generator = name_generator
        self._mime_type_guesser = mime_type_guesser
        self._is_pre_compressed = is_pre_compressed
        self._stream_body = stream_body

    def should_use_precompressed(self):
        return self._is_pre_compressed and "gzip" in self.request.headers.get(
            "Accept-Encoding", ""
        )

    def get(self, path, include_body=True):
        if self._access_validation is not None:
            self._access_validation(self.request)
        if self._path_validation is not None:
            self._path_validation(path)

        if self.should_use_precompressed():
            if os.path.exists(os.path.join(self.root, path + ".gz")):
                self.set_header("Content-Encoding", "gzip")
                path = path + ".gz"
            else:
                logging.getLogger(__name__).warning(
                    "Precompressed assets expected but {}.gz does not exist "
                    "in {}, using plain file instead.".format(path, self.root)
                )

        if self._stream_body:
            return self.streamed_get(path, include_body=include_body)
        else:
            return tornado.web.StaticFileHandler.get(
                self, path, include_body=include_body
            )

    @tornado.gen.coroutine
    def streamed_get(self, path, include_body=True):
        """
        Version of StaticFileHandler.get that doesn't support ranges or ETag but streams the content. Helpful for files
        that might still change while being transmitted (e.g. log files)
        """

        # Set up our path instance variables.
        self.path = self.parse_url_path(path)
        del path  # make sure we don't refer to path instead of self.path again
        absolute_path = self.get_absolute_path(self.root, self.path)
        self.absolute_path = self.validate_absolute_path(self.root, absolute_path)
        if self.absolute_path is None:
            return

        content_type = self.get_content_type()
        if content_type:
            self.set_header("Content-Type", content_type)
        self.set_extra_headers(self.path)

        if include_body:
            content = self.get_content(self.absolute_path)
            if isinstance(content, bytes):
                content = [content]
            for chunk in content:
                try:
                    self.write(chunk)
                    yield self.flush()
                except tornado.iostream.StreamClosedError:
                    return
        else:
            assert self.request.method == "HEAD"

    def set_extra_headers(self, path):
        if self._as_attachment:
            filename = None
            if callable(self._name_generator):
                filename = self._name_generator(path)
            if filename is None:
                filename = os.path.basename(path)

            filename = tornado.escape.url_escape(filename, plus=False)
            self.set_header(
                "Content-Disposition",
                "attachment; filename=\"{}\"; filename*=UTF-8''{}".format(
                    filename, filename
                ),
            )

        if not self._allow_client_caching:
            self.set_header("Cache-Control", "max-age=0, must-revalidate, private")
            self.set_header("Expires", "-1")

        self.set_header("X-Original-Content-Length", str(self.get_content_size()))

    @property
    def original_absolute_path(self):
        """The path of the uncompressed file corresponding to the compressed file"""
        if self._is_pre_compressed:
            return self.absolute_path.rstrip(".gz")
        return self.absolute_path

    def compute_etag(self):
        if self._etag_generator is not None:
            etag = self._etag_generator(self)
        else:
            etag = str(self.get_content_version(self.absolute_path))

        if not etag.endswith('"'):
            etag = f'"{etag}"'
        return etag

    # noinspection PyAttributeOutsideInit
    def get_content_type(self):
        if self._mime_type_guesser is not None:
            type = self._mime_type_guesser(self.original_absolute_path)
            if type is not None:
                return type

        correct_absolute_path = None
        try:
            # reset self.absolute_path temporarily
            if self.should_use_precompressed():
                correct_absolute_path = self.absolute_path
                self.absolute_path = self.original_absolute_path
            return tornado.web.StaticFileHandler.get_content_type(self)
        finally:
            # restore self.absolute_path
            if self.should_use_precompressed() and correct_absolute_path is not None:
                self.absolute_path = correct_absolute_path

    @classmethod
    def get_content_version(cls, abspath):
        import os
        import stat

        return os.stat(abspath)[stat.ST_MTIME]


class StorageFileDownloadHandler(
    RequestlessExceptionLoggingMixin, CorsSupportMixin, tornado.web.RequestHandler
):
    def initialize(self, access_validation=None):
        super().initialize()

        from octoprint.server import fileManager

        self._access_validation = access_validation
        self._file_manager = fileManager

    @tornado.gen.coroutine
    def get(self, storage: str, path: str, include_body=True):
        from octoprint.filemanager import get_mime_type, valid_file_type

        if self._access_validation is not None:
            self._access_validation(self.request)

        if (
            storage not in self._file_manager.registered_storages
            or not self._file_manager.file_exists(storage, path)
            or not self._file_manager.capabilities(storage).read_file
            or not valid_file_type(path)
        ):
            raise tornado.web.HTTPError(404)

        storage_entry = self._file_manager.get_storage_entry(storage, path)
        if storage_entry is None:
            raise tornado.web.HTTPError(
                404
            )  # shouldn't happen, but better safe than sorry

        filename = storage_entry.name
        size = storage_entry.size

        ### Range handling adapted from tornado.web.StaticFileHandler
        self.set_header("Accept-Ranges", "bytes")

        request_range = None
        range_header = self.request.headers.get("Range")
        if range_header:
            # As per RFC 2616 14.16, if an invalid Range header is specified,
            # the request will be treated as if the header didn't exist.
            request_range = _parse_request_range(range_header)

        start = end = None
        if (
            size is not None and request_range
        ):  # we only eval range requests if we have a size
            start, end = request_range
            if start is not None and start < 0:
                start += size
                if start < 0:
                    start = 0
            if (
                start is not None
                and (start >= size or (end is not None and start >= end))
            ) or end == 0:
                # As per RFC 2616 14.35.1, a range is not satisfiable only: if
                # the first requested byte is equal to or greater than the
                # content, or when a suffix with length 0 is specified.
                # https://tools.ietf.org/html/rfc7233#section-2.1
                # A byte-range-spec is invalid if the last-byte-pos value is present
                # and less than the first-byte-pos.
                self.set_status(416)  # Range Not Satisfiable
                self.set_header("Content-Type", "text/plain")
                self.set_header("Content-Range", f"bytes */{size}")
                return
            if end is not None and end > size:
                # Clients sometimes blindly use a large range to limit their
                # download size; cap the endpoint at the actual file size.
                end = size
            # Note: only return HTTP 206 if less than the entire range has been
            # requested. Not only is this semantically correct, but Chrome
            # refuses to play audio if it gets an HTTP 206 in response to
            # ``Range: bytes=0-``.
            if size != (end or size) - (start or 0):
                self.set_status(206)  # Partial Content
                self.set_header(
                    "Content-Range",
                    _get_content_range(start, end, size),
                )

        if start is not None and end is not None:  # range request w/ start & end
            content_length = end - start
        elif end is not None:  # range request w/ end
            content_length = end
        elif start is not None:  # range request w/ start
            content_length = size - start
        else:
            content_length = size  # no range request evaluated

        if content_length is not None:
            self.set_header("Content-Length", content_length)
            self.set_header("X-Original-Content-Length", str(content_length))
        ### /Range handling

        content_type = get_mime_type(filename)
        if content_type:
            self.set_header("Content-Type", content_type)

        escaped_filename = tornado.escape.url_escape(filename, plus=False)
        self.set_header(
            "Content-Disposition",
            f"attachment; filename=\"{escaped_filename}\"; filename*=UTF-8''{escaped_filename}",
        )

        # FIXME implement cache control via ETag and/or last modified, if possible for storage
        self.set_header("Cache-Control", "max-age=0, must-revalidate, private")
        self.set_header("Expires", "-1")

        if include_body:
            handle = None
            try:
                handle = self._file_manager.read_file(storage, path)

                if start is not None:
                    handle.seek(start)
                if end is not None:
                    remaining = end - (start or 0)
                else:
                    remaining = None

                while True:
                    chunk_size = 64 * 1024
                    if remaining is not None and remaining < chunk_size:
                        chunk_size = remaining
                    chunk = handle.read(chunk_size)

                    if len(chunk) == 0:
                        if remaining is not None:
                            assert remaining == 0
                        break  # EOF

                    try:
                        if remaining is not None:
                            remaining -= len(chunk)
                        self.write(chunk)
                        yield self.flush()
                    except tornado.iostream.StreamClosedError:
                        return

            finally:
                if handle:
                    handle.close()

        else:
            assert self.request.method == "HEAD"


class StorageThumbnailDownloadHandler(
    RequestlessExceptionLoggingMixin, CorsSupportMixin, tornado.web.RequestHandler
):
    SIZEHINT_PATTERN = re.compile(r"^\d+x\d+$")

    def initialize(self, access_validation=None):
        super().initialize()

        from octoprint.server import fileManager

        self._access_validation = access_validation
        self._file_manager = fileManager

    @tornado.gen.coroutine
    def get(self, storage: str, path: str, include_body=True):
        if self._access_validation is not None:
            self._access_validation(self.request)

        if (
            storage not in self._file_manager.registered_storages
            or not self._file_manager.capabilities(storage).thumbnails
            or not self._file_manager.has_thumbnail(storage, path)
        ):
            raise tornado.web.HTTPError(404)

        file_data = self._file_manager.get_storage_entry(storage, path)
        if file_data is None:
            raise tornado.web.HTTPError(404)

        sizehint = self.request.arguments.get("size")
        if sizehint:
            sizehint = sizehint[0].decode("utf-8")
            if not self.SIZEHINT_PATTERN.fullmatch(sizehint):
                sizehint = None

        platehint = self.request.arguments.get("plate")
        if platehint:
            try:
                platehint = int(platehint[0].decode("utf-8"))
            except ValueError:
                platehint = None

        if include_body:
            handle = None
            try:
                thumbnail = self._file_manager.read_thumbnail(
                    storage, path, platehint=platehint, sizehint=sizehint
                )
                if thumbnail is None:
                    raise tornado.web.HTTPError(404)

                meta, handle = thumbnail

                self._set_headers_from_meta(meta)

                while True:
                    chunk = handle.read()
                    if len(chunk) == 0:
                        break  # EOF

                    try:
                        self.write(chunk)
                        yield self.flush()
                    except tornado.iostream.StreamClosedError:
                        return
            finally:
                if handle:
                    handle.close()

        else:
            assert self.request.method == "HEAD"

            meta = self._file_manager.get_thumbnail(
                storage, path, platehint=platehint, sizehint=sizehint
            )
            if not meta:
                raise tornado.web.HTTPError(404)

            self._set_headers_from_meta(meta)

    def _set_headers_from_meta(self, meta):
        if not meta.mime.startswith("image/"):
            raise tornado.web.HTTPError(404)
        self.set_header("Content-Type", meta.mime)

        if meta.size >= 0:
            self.set_header("Content-Length", meta.size)

        if meta.last_modified:
            from email.utils import format_datetime

            self.set_header("Last-Modified", format_datetime(meta.last_modified))


##~~ URL Forward Handler for forwarding requests to a preconfigured static URL


class UrlProxyHandler(
    RequestlessExceptionLoggingMixin, CorsSupportMixin, tornado.web.RequestHandler
):
    """
    `tornado.web.RequestHandler <http://tornado.readthedocs.org/en/branch4.0/web.html#request-handlers>`_ that proxies
    requests to a preconfigured url and returns the response. Allows delivery of the requested content as attachment
    and access validation through an optional callback.

    This will use `tornado.httpclient.AsyncHTTPClient <http://tornado.readthedocs.org/en/branch4.0/httpclient.html#tornado.httpclient.AsyncHTTPClient>`_
    for making the request to the configured endpoint and return the body of the client response with the status code
    from the client response and the following headers:

      * ``Date``, ``Cache-Control``, ``Expires``, ``ETag``, ``Server``, ``Content-Type`` and ``Location`` will be copied over.
      * If ``as_attachment`` is set to True, ``Content-Disposition`` will be set to ``attachment``. If ``basename`` is
        set including the attachment's ``filename`` attribute will be set to the base name followed by the extension
        guessed based on the MIME type from the ``Content-Type`` header of the response. If no extension can be guessed
        no ``filename`` attribute will be set.

    Keyword Arguments:
       url (str): URL to forward any requests to. A 404 response will be returned if this is not set. Defaults to ``None``.
       as_attachment (bool): Whether to serve files with ``Content-Disposition: attachment`` header (``True``)
           or not. Defaults to ``False``.
       basename (str): base name of file names to return as part of the attachment header, see above. Defaults to ``None``.
       access_validation (function): Callback to call in the ``get`` method to validate access to the resource. Will
           be called with ``self.request`` as parameter which contains the full tornado request object. Should raise
           a ``tornado.web.HTTPError`` if access is not allowed in which case the request will not be further processed.
           Defaults to ``None`` and hence no access validation being performed.
    """

    def initialize(
        self, url=None, as_attachment=False, basename=None, access_validation=None
    ):
        tornado.web.RequestHandler.initialize(self)
        self._url = url
        self._as_attachment = as_attachment
        self._basename = basename
        self._access_validation = access_validation

    @tornado.gen.coroutine
    def get(self, *args, **kwargs):
        if self._access_validation is not None:
            self._access_validation(self.request)

        if self._url is None:
            raise tornado.web.HTTPError(404)

        client = tornado.httpclient.AsyncHTTPClient()
        r = tornado.httpclient.HTTPRequest(
            url=self._url,
            method=self.request.method,
            body=self.request.body,
            headers=self.request.headers,
            follow_redirects=False,
            allow_nonstandard_methods=True,
        )

        try:
            return client.fetch(r, self.handle_response)
        except tornado.web.HTTPError as e:
            if hasattr(e, "response") and e.response:
                self.handle_response(e.response)
            else:
                raise tornado.web.HTTPError(500) from e

    def handle_response(self, response):
        if response.error and not isinstance(response.error, tornado.web.HTTPError):
            raise tornado.web.HTTPError(500)

        filename = None

        self.set_status(response.code)
        for name in (
            "Date",
            "Cache-Control",
            "Server",
            "Content-Type",
            "Location",
            "Expires",
            "ETag",
        ):
            value = response.headers.get(name)
            if value:
                self.set_header(name, value)

                if name == "Content-Type":
                    filename = self.get_filename(value)

        if self._as_attachment:
            if filename is not None:
                self.set_header(
                    "Content-Disposition", "attachment; filename=%s" % filename
                )
            else:
                self.set_header("Content-Disposition", "attachment")

        if response.body:
            self.write(response.body)
        self.finish()

    def get_filename(self, content_type):
        if not self._basename:
            return None

        typeValue = [x.strip() for x in content_type.split(";")]
        if len(typeValue) == 0:
            return None

        extension = mimetypes.guess_extension(typeValue[0])
        if not extension:
            return None

        return f"{self._basename}{extension}"


class StaticDataHandler(
    RequestlessExceptionLoggingMixin, CorsSupportMixin, tornado.web.RequestHandler
):
    """
    `tornado.web.RequestHandler <http://tornado.readthedocs.org/en/branch4.0/web.html#request-handlers>`_ that returns
    static ``data`` of a configured ``content_type``.

    Keyword Arguments:
       data (str): The data with which to respond
       content_type (str): The content type with which to respond. Defaults to ``text/plain``
    """

    def initialize(self, data="", content_type="text/plain"):
        self.data = data
        self.content_type = content_type

    def get(self, *args, **kwargs):
        self.set_status(200)
        self.set_header("Content-Type", self.content_type)
        self.write(self.data)
        self.flush()
        self.finish()


class GeneratingDataHandler(
    RequestlessExceptionLoggingMixin, CorsSupportMixin, tornado.web.RequestHandler
):
    """
    A `RequestHandler` that generates data from a generator function and returns it to the client.

    Keyword Arguments:
        generator (function): A generator function that returns the data to be written to the client. The function
            will be called without any parameters.
        content_type (str): The content type with which to respond. Defaults to `text/plain`
        as_attachment (bool | str): Whether to serve files with `Content-Disposition: attachment` header (`True`)
            or not. Defaults to `False`. If a string is given it will be used as the filename of the attachment.
        access_validation (function): Callback to call in the `get` method to validate access to the resource. Will
            be called with `self.request` as parameter which contains the full tornado request object. Should raise
            a `tornado.web.HTTPError` if access is not allowed in which case the request will not be further processed.
            Defaults to `None` and hence no access validation being performed.
    """

    def initialize(
        self,
        generator=None,
        content_type="text/plain",
        as_attachment=False,
        access_validation=None,
    ):
        super().initialize()
        self._generator = generator
        self._content_type = content_type
        self._as_attachment = as_attachment
        self._access_validation = access_validation

    @tornado.gen.coroutine
    def get(self, *args, **kwargs):
        if self._access_validation is not None:
            self._access_validation(self.request)

        self.set_status(200)
        self.set_header("Content-Type", self._content_type)
        self.set_content_disposition()
        for data in self._generator():
            self.write(data)
            yield self.flush()
        self.finish()

    def set_content_disposition(self):
        if self._as_attachment:
            if isinstance(self._as_attachment, str):
                self.set_header(
                    "Content-Disposition", f"attachment; filename={self._as_attachment}"
                )
            else:
                self.set_header("Content-Disposition", "attachment")


class WebcamSnapshotHandler(GeneratingDataHandler):
    """
    `GeneratingDataHandler` that returns a snapshot from the configured webcam.

    Keyword Arguments:
        as_attachment (bool | str): Whether to serve files with `Content-Disposition: attachment` header (`True`)
            or not. Defaults to `False`. If a string is given it will be used as the filename of the attachment.
        access_validation (function): Callback to call in the `get` method to validate access to the resource. Will
            be called with `self.request` as parameter which contains the full tornado request object. Should raise
            a `tornado.web.HTTPError` if access is not allowed in which case the request will not be further processed.
            Defaults to `None` and hence no access validation being performed.
    """

    def initialize(self, as_attachment=False, access_validation=None):
        super().initialize(
            content_type="image/jpeg",
            as_attachment=as_attachment,
            access_validation=access_validation,
        )

    @tornado.gen.coroutine
    def get(self, *args, **kwargs):
        if self._access_validation is not None:
            self._access_validation(self.request)

        import functools

        from octoprint.webcams import get_snapshot_webcam

        webcam = get_snapshot_webcam()
        if not webcam:
            raise tornado.web.HTTPError(404)

        generator = functools.partial(
            webcam.providerPlugin.take_webcam_snapshot, webcam.config.name
        )

        self.set_status(200)
        self.set_header("Content-Type", self._content_type)
        self.set_content_disposition()
        for data in generator():
            self.write(data)
            yield self.flush()
        self.finish()


class DeprecatedEndpointHandler(CorsSupportMixin, tornado.web.RequestHandler):
    """
    `tornado.web.RequestHandler <http://tornado.readthedocs.org/en/branch4.0/web.html#request-handlers>`_ that redirects
    to another ``url`` and logs a deprecation warning.

    Keyword Arguments:
       url (str): URL to which to redirect
    """

    def initialize(self, url):
        self._url = url
        self._logger = logging.getLogger(__name__)

    def _handle_method(self, *args, **kwargs):
        to_url = self._url.format(*args)
        self._logger.info(
            f"Redirecting deprecated endpoint {self.request.path} to {to_url}"
        )
        self.redirect(to_url, permanent=True)

    # make all http methods trigger _handle_method
    get = _handle_method
    post = _handle_method
    put = _handle_method
    patch = _handle_method
    delete = _handle_method
    head = _handle_method
    options = _handle_method


class StaticZipBundleHandler(CorsSupportMixin, tornado.web.RequestHandler):
    def initialize(
        self,
        files=None,
        as_attachment=True,
        attachment_name=None,
        access_validation=None,
        compress=False,
    ):
        if files is None:
            files = []
        if as_attachment and not attachment_name:
            raise ValueError("attachment name must be set if as_attachment is True")

        self._files = files
        self._as_attachment = as_attachment
        self._attachment_name = attachment_name
        self._access_validator = access_validation
        self._compress = compress

    def get(self, *args, **kwargs):
        if self._access_validator is not None:
            self._access_validator(self.request)
        return self.stream_zip(self._files)

    def get_attachment_name(self):
        return self._attachment_name

    def normalize_files(self, files):
        result = []
        for f in files:
            if isinstance(f, str):
                result.append({"path": f})
            elif isinstance(f, dict) and ("path" in f or "iter" in f or "content" in f):
                result.append(f)
        return result

    @tornado.gen.coroutine
    def stream_zip(self, files):
        self.set_header("Content-Type", "application/zip")
        if self._as_attachment:
            self.set_header(
                "Content-Disposition",
                f'attachment; filename="{self.get_attachment_name()}"',
            )

        z = ZipStream(sized=True)
        if self._compress:
            try:
                z = ZipStream(compress_type=ZIP_DEFLATED)
            except RuntimeError:
                # no zlib support
                pass

        for f in self.normalize_files(files):
            name = f.get("name")
            path = f.get("path")
            data = f.get("iter") or f.get("content")

            if path:
                z.add_path(path, arcname=name)
            elif data and name:
                z.add(data, arcname=name)

        if z.sized:
            self.set_header("Content-Length", len(z))
        self.set_header("Last-Modified", z.last_modified)

        for chunk in z:
            try:
                self.write(chunk)
                yield self.flush()
            except tornado.iostream.StreamClosedError:
                return


class DynamicZipBundleHandler(StaticZipBundleHandler):
    # noinspection PyMethodOverriding
    def initialize(
        self,
        path_validation=None,
        path_processor=None,
        as_attachment=True,
        attachment_name=None,
        access_validation=None,
        compress=False,
    ):
        if as_attachment and not attachment_name:
            raise ValueError("attachment name must be set if as_attachment is True")

        self._path_validator = path_validation
        self._path_processor = path_processor
        self._as_attachment = as_attachment
        self._attachment_name = attachment_name
        self._access_validator = access_validation
        self._compress = compress

    def get(self, *args, **kwargs):
        if self._access_validator is not None:
            self._access_validator(self.request)

        files = list(
            map(octoprint.util.to_unicode, self.request.query_arguments.get("files", []))
        )
        return self._get_files_zip(files)

    def post(self, *args, **kwargs):
        if self._access_validator is not None:
            self._access_validator(self.request)

        import json

        content_type = self.request.headers.get("Content-Type", "")
        try:
            if "application/json" in content_type:
                data = json.loads(self.request.body)
            else:
                data = self.request.body_arguments
        except Exception as exc:
            raise tornado.web.HTTPError(400) from exc

        return self._get_files_zip(
            list(map(octoprint.util.to_unicode, data.get("files", [])))
        )

    def _get_files_zip(self, files):
        files = self.normalize_files(files)
        if not files:
            raise tornado.web.HTTPError(400)

        for f in files:
            if "path" in f:
                if callable(self._path_processor):
                    path = self._path_processor(f["path"])
                    if isinstance(path, tuple):
                        f["name"], f["path"] = path
                    else:
                        f["path"] = path
                self._path_validator(f["path"])

        return self.stream_zip(files)


class StorageBulkDownloadHandler(DynamicZipBundleHandler):
    def initialize(
        self,
        access_validation=None,
        as_attachment=True,
        attachment_name=None,
        compress=False,
    ):
        if as_attachment and not attachment_name:
            raise ValueError("attachment name must be set if is_attachment is True")

        from octoprint.server import fileManager

        self._access_validator = access_validation
        self._as_attachment = as_attachment
        self._attachment_name = attachment_name
        self._compress = compress

        self._file_manager = fileManager

    def get(self, storage: str):
        if self._access_validator is not None:
            self._access_validator(self.request)

        files = list(
            map(octoprint.util.to_unicode, self.request.query_arguments.get("files", []))
        )
        return self._get_files_zip(storage, files)

    def post(self, storage: str):
        if self._access_validator is not None:
            self._access_validator(self.request)

        import json

        content_type = self.request.headers.get("Content-Type", "")
        try:
            if "application/json" in content_type:
                data = json.loads(self.request.body)
            else:
                data = self.request.body_arguments
        except Exception as exc:
            raise tornado.web.HTTPError(400) from exc

        return self._get_files_zip(
            storage, list(map(octoprint.util.to_unicode, data.get("files", [])))
        )

    def _get_files_zip(self, storage: str, files: dict):
        from octoprint.filemanager.storage import StorageError

        files = self.normalize_files(files)
        if not files:
            raise tornado.web.HTTPError(400)

        if not self._file_manager.capabilities(storage).read_file:
            raise tornado.web.HTTPError(404)

        def contents(storage: str, path: str):
            try:
                handle = self._file_manager.read_file(storage, path)

                while True:
                    chunk = handle.read()
                    if len(chunk) == 0:
                        break  # EOF
                    yield chunk
            finally:
                if handle:
                    handle.close()

        to_pack = []
        for f in files:
            path = f.get("path")
            if not path:
                continue

            try:
                to_pack.append(
                    {
                        "name": path,
                        "iter": contents(storage, path),
                    }
                )
            except StorageError:
                continue

        return self.stream_zip(to_pack)


class SystemInfoBundleHandler(CorsSupportMixin, tornado.web.RequestHandler):
    # noinspection PyMethodOverriding
    def initialize(self, access_validation=None):
        self._access_validator = access_validation

    @tornado.gen.coroutine
    def get(self, *args, **kwargs):
        if self._access_validator is not None:
            self._access_validator(self.request)

        from octoprint.cli.systeminfo import (
            get_systeminfo,
            get_systeminfo_bundle,
            get_systeminfo_bundle_name,
        )
        from octoprint.server import (
            connectivityChecker,
            environmentDetector,
            pluginManager,
            printer,
            safe_mode,
        )
        from octoprint.settings import settings

        systeminfo = get_systeminfo(
            environmentDetector,
            connectivityChecker,
            settings(),
            {
                "browser.user_agent": self.request.headers.get("User-Agent"),
                "octoprint.safe_mode": safe_mode is not None,
                "systeminfo.generator": "zipapi",
            },
        )

        z = get_systeminfo_bundle(
            systeminfo,
            settings().getBaseFolder("logs"),
            printer=printer,
            plugin_manager=pluginManager,
        )

        self.set_header("Content-Type", "application/zip")
        self.set_header(
            "Content-Disposition",
            f'attachment; filename="{get_systeminfo_bundle_name()}"',
        )
        if z.sized:
            self.set_header("Content-Length", len(z))
        self.set_header("Last-Modified", z.last_modified)

        for chunk in z:
            try:
                self.write(chunk)
                yield self.flush()
            except tornado.iostream.StreamClosedError:
                return

    def get_attachment_name(self):
        import time

        return "octoprint-systeminfo-{}.zip".format(time.strftime("%Y%m%d%H%M%S"))


class GlobalHeaderTransform(tornado.web.OutputTransform):
    HEADERS = {}
    FORCED_HEADERS = {}
    REMOVED_HEADERS = []

    @classmethod
    def for_headers(cls, name, headers=None, forced_headers=None, removed_headers=None):
        if headers is None:
            headers = {}
        if forced_headers is None:
            forced_headers = {}
        if removed_headers is None:
            removed_headers = []

        return type(
            name,
            (GlobalHeaderTransform,),
            {
                "HEADERS": headers,
                "FORCED_HEADERS": forced_headers,
                "REMOVED_HEADERS": removed_headers,
            },
        )

    def __init__(self, request):
        tornado.web.OutputTransform.__init__(self, request)

    def transform_first_chunk(self, status_code, headers, chunk, finishing):
        for header, value in self.HEADERS.items():
            if header not in headers:
                headers[header] = value
        for header, value in self.FORCED_HEADERS.items():
            headers[header] = value
        for header in self.REMOVED_HEADERS:
            del headers[header]
        return status_code, headers, chunk


# ~~ Factory method for creating Flask access validation wrappers from the Tornado request context


def access_validation_factory(app, validator, *args):
    """
    Creates an access validation wrapper using the supplied validator.

    :param validator: the access validator to use inside the validation wrapper
    :return: an access validator taking a request as parameter and performing the request validation
    """

    # noinspection PyProtectedMember
    def f(request):
        """
        Creates a custom wsgi and Flask request context in order to be able to process user information
        stored in the current session.

        :param request: The Tornado request for which to create the environment and context
        """
        import flask
        from werkzeug.exceptions import HTTPException

        wsgi_environ = WsgiInputContainer.environ(request)
        with app.request_context(wsgi_environ):
            try:
                app.session_interface.open_session(app, flask.request)
                app.login_manager._load_user()
                validator(flask.request, *args)
            except tornado.web.HTTPError:
                raise
            except HTTPException as e:
                raise tornado.web.HTTPError(e.code) from e
            except Exception as e:
                raise tornado.web.HTTPError(500) from e

    return f


def path_validation_factory(path_filter, status_code=404):
    """
    Creates a request path validation wrapper returning the defined status code if the supplied path_filter returns False.

    :param path_filter: the path filter to use on the requested path, should return False for requests that should
       be responded with the provided error code.
    :return: a request path validator taking a request path as parameter and performing the request validation
    """

    def f(path):
        if not path_filter(path):
            raise tornado.web.HTTPError(status_code)

    return f


def validation_chain(*validators):
    def f(request):
        for validator in validators:
            validator(request)

    return f


##~~ taken from tornado.httputil


def _parse_request_range(
    range_header: str,
) -> tuple[int | None, int | None] | None:
    """Parses a Range header.

    Returns either ``None`` or tuple ``(start, end)``.
    Note that while the HTTP headers use inclusive byte positions,
    this method returns indexes suitable for use in slices.

    >>> start, end = _parse_request_range("bytes=1-2")
    >>> start, end
    (1, 3)
    >>> [0, 1, 2, 3, 4][start:end]
    [1, 2]
    >>> _parse_request_range("bytes=6-")
    (6, None)
    >>> _parse_request_range("bytes=-6")
    (-6, None)
    >>> _parse_request_range("bytes=-0")
    (None, 0)
    >>> _parse_request_range("bytes=")
    (None, None)
    >>> _parse_request_range("foo=42")
    >>> _parse_request_range("bytes=1-2,6-10")

    Note: only supports one range (ex, ``bytes=1-2,6-10`` is not allowed).

    See [0] for the details of the range header.

    [0]: http://greenbytes.de/tech/webdav/draft-ietf-httpbis-p5-range-latest.html#byte.ranges
    """
    unit, _, value = range_header.partition("=")
    unit, value = unit.strip(), value.strip()
    if unit != "bytes":
        return None
    start_b, _, end_b = value.partition("-")
    try:
        start = _int_or_none(start_b)
        end = _int_or_none(end_b)
    except ValueError:
        return None
    if end is not None:
        if start is None:
            if end != 0:
                start = -end
                end = None
        else:
            end += 1
    return (start, end)


def _get_content_range(start: int | None, end: int | None, total: int) -> str:
    """Returns a suitable Content-Range header:

    >>> print(_get_content_range(None, 1, 4))
    bytes 0-0/4
    >>> print(_get_content_range(1, 3, 4))
    bytes 1-2/4
    >>> print(_get_content_range(None, None, 4))
    bytes 0-3/4
    """
    start = start or 0
    end = (end or total) - 1
    return f"bytes {start}-{end}/{total}"


def _int_or_none(val: str) -> int | None:
    val = val.strip()
    if val == "":
        return None
    return int(val)
