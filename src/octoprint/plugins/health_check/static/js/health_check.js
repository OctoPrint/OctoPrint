$(function () {
    function HealthCheckViewModel(parameters) {
        var self = this;

        self.loginState = parameters[0];
        self.access = parameters[1];
        self.settings = parameters[2];

        self.lastCheck = undefined;
        self.checkResults = ko.observableArray();
        self.unackedCheckResults = ko.observable(false);

        self.healthCheckDialog = undefined;
        self.healthCheckDialogContent = undefined;

        self.additionalHandlers = undefined;

        self._pythonEOLNotification = undefined;

        self.alertClass = (item) => {
            switch (item.result) {
                case "warning": {
                    return "alert-warning";
                }
                case "issue": {
                    return "alert-error";
                }
                case "info": {
                    return "alert-info";
                }
                case "ok":
                default: {
                    return "alert-success";
                }
            }
        };

        self.bubbleColor = ko.pureComputed(() => {
            const checkResults = self.checkResults();
            if (checkResults.length === 0) return "#00ff00";

            const results = _.pluck(checkResults, "result");

            if (_.some(_.map(results, (x) => x === "issue"))) {
                return "#990000";
            } else if (_.some(_.map(results, (x) => x === "warning"))) {
                return "#ee9900";
            } else {
                return "#000099";
            }
        });

        self.compareCheckResult = (a, b) => {
            const tA = a.title.toUpperCase();
            const tB = b.title.toUpperCase();

            if (tA < tB) return -1;
            if (tA > tB) return +1;
            return 0;
        };

        self.infoResults = ko.pureComputed(() => {
            return self._filteredResults("info");
        });

        self.warningResults = ko.pureComputed(() => {
            return self._filteredResults("warning");
        });

        self.issueResults = ko.pureComputed(() => {
            return self._filteredResults("issue");
        });

        self._filteredResults = (severity) => {
            return _.filter(self.checkResults(), (x) => x.result === severity).sort(
                self.compareCheckResult
            );
        };

        self.showHealthCheckDialog = () => {
            if (
                !self.loginState.hasPermission(
                    self.access.permissions.PLUGIN_HEALTH_CHECK_CHECK
                )
            )
                return;

            self.healthCheckDialogContent.scrollTop(0);

            if (!self.healthCheckDialog.hasClass("in")) {
                self.healthCheckDialog
                    .modal({
                        minHeight: function () {
                            return Math.max($.fn.modal.defaults.maxHeight() - 80, 250);
                        }
                    })
                    .css({
                        "margin-left": function () {
                            return -($(this).width() / 2);
                        }
                    });
            }

            return false;
        };

        self.toggleAcked = (result) => {
            result.acked(!result.acked());
            self._saveAcked();
        };

        self.ackAllCheckResults = () => {
            const results = self.checkResults();
            results.forEach((result) => {
                result.acked(true);
            });
            self._saveAcked();
        };

        self.requestData = (refresh) => {
            if (
                !self.loginState.hasPermission(
                    self.access.permissions.PLUGIN_HEALTH_CHECK_CHECK
                )
            ) {
                return $.Deferred().reject().promise();
            }

            return OctoPrint.plugins.health_check.get(refresh).done(self.fromResponse);
        };

        self.fromResponse = (response) => {
            self.lastCheck = response.health;

            const acked = self._loadAcked();

            const results = [];
            _.each(_.keys(self.lastCheck), (key) => {
                let handler = self[`_fromResponse_${key}`];
                if (handler === undefined) {
                    handler = self.additionalHandlers[key];
                }

                if (handler === undefined) return;

                const result = self.lastCheck[key]["result"];
                const context = self.lastCheck[key]["context"];
                const hash = self.lastCheck[key]["hash"];
                if (result === "ok") return;

                const handlerResult = handler(result, context);
                if (handlerResult) {
                    handlerResult.key = key;
                    handlerResult.hash = hash;
                    handlerResult.acked = ko.observable(acked[key] === hash);
                    results.push(handlerResult);
                }
            });

            self.checkResults(results);
            self._saveAcked();
        };

        self._fromResponse_python_eol = (result, context) => {
            const COOKIE_NAME = "python_eol_notified";
            const COOKIE_VALUE = `${context.version};${context.date}`;

            if (self._pythonEOLNotification) {
                self._pythonEOLNotification.remove();
                self._pythonEOLNotification = undefined;
            }

            if (result === "ok") return;

            let eolStatement, eolTitle;
            if (context.soon) {
                eolStatement = gettext(
                    "Your Python version %(python)s is nearing its end of life (%(date)s)."
                );
                eolTitle = gettext("Soon to be outdated Python");
            } else {
                eolStatement = gettext(
                    "Your Python version %(python)s is past its end of life (%(date)s)."
                );
                eolTitle = gettext("Outdated Python");
            }

            if (context.last_octoprint) {
                octoprintStatement = _.sprintf(
                    gettext(
                        "OctoPrint %(octoprint)s will be the last version to support this Python version."
                    ),
                    {octoprint: _.escape(context.last_octoprint)}
                );
            } else {
                octoprintStatement = gettext(
                    "A future version of OctoPrint will drop support for this Python version."
                );
            }

            const html =
                "<p>" +
                _.sprintf(eolStatement, {
                    python: _.escape(context.version),
                    date: _.escape(context.date)
                }) +
                " " +
                octoprintStatement +
                " " +
                gettext("You should upgrade as soon as possible!") +
                "</p>" +
                "<p>" +
                gettext("Please refer to the FAQ for recommended upgrade workflows:") +
                "</p>" +
                "<p><a href='https://faq.octoprint.org/python-update' target='_blank' rel='noopener noreferrer'>How to migrate to another Python version</a></p>";

            const notification =
                html +
                "<p><small>" +
                gettext(
                    "This will be shown again every 30 days until you have upgraded your Python."
                ) +
                "</small></p>";

            const currentCookieValue = OctoPrint.getCookie(COOKIE_NAME);
            if (currentCookieValue !== "true" && currentCookieValue !== COOKIE_VALUE) {
                self._pythonEOLNotification = new PNotify({
                    title: gettext("Warning"),
                    text: notification,
                    hide: false,
                    type: result == "warning" ? "warning" : "error"
                });
                self._pythonEOLNotification.elem.attr(
                    "data-test-id",
                    "notification-python-eol"
                );

                OctoPrint.setCookie(
                    COOKIE_NAME,
                    COOKIE_VALUE,
                    {maxage: 30 * 24 * 60 * 60} // 30d
                );
            }

            return {
                title: gettext("Outdated Python"),
                html: html,
                result: result
            };
        };

        self._fromResponse_octoprint_freshness = (result, context) => {
            if (result === "ok") return;

            const html =
                "<p>" +
                gettext("Your OctoPrint version is outdated.") +
                "</p><p>" +
                _.sprintf(
                    gettext(
                        "There are %(count)d newer releases. You have <strong>%(current)s</strong>, the latest is <strong>%(latest)s</strong>."
                    ),
                    {
                        count: context.newer.length,
                        current: _.escape(context.version),
                        latest: _.escape(context.newer[0])
                    }
                ) +
                "</p><p>" +
                gettext("You should update as soon as possible.") +
                "</p>";

            return {
                title: gettext("Outdated OctoPrint"),
                html: html,
                result: result
            };
        };

        self._fromResponse_filesystem_storage = (result, context) => {
            if (result === "ok") return;

            let statement, title;
            if (result === "warning") {
                title = gettext("Storage starting to run out");
                statement = gettext(
                    "One or more folders that OctoPrint uses are starting to run out of space."
                );
            } else {
                title = gettext("Storage close to running out");
                statement = gettext(
                    "One or more folders that OctoPrint uses are about to run out of space."
                );
            }

            const fillState = gettext("%(usage)f%% filled");
            const threshold =
                self.settings.settings.plugins.health_check.checks.filesystem_storage.warning_threshold();
            const folders = _.map(_.keys(context), (folder) => {
                const usage = context[folder];
                return (
                    "<li><code>" +
                    (usage > threshold ? "<strong>" : "") +
                    folder +
                    "</code>: " +
                    _.sprintf(fillState, {usage: usage}) +
                    (usage > threshold ? "</strong>" : "") +
                    "</li>"
                );
            });

            const html =
                "<p>" +
                statement +
                "</p>" +
                "<p><ul>" +
                folders.join("") +
                "</ul></p><p>" +
                gettext(
                    "Please free up some space to ensure OctoPrint will continue to function as expected."
                ) +
                "</p>";

            return {
                title: title,
                html: html,
                result: result
            };
        };

        self._fromResponse_global_api_key = (result, context) => {
            if (result === "ok") return;

            const title = gettext("Deprecated global API key detected");
            const html =
                "<p>" +
                gettext("Your OctoPrint instance has a global API key set.") +
                "</p><p>" +
                _.sprintf(
                    gettext(
                        'It is recommended to no longer use the global API key as it\'s one single key that gives full admin access to your whole OctoPrint instance. It will be removed in OctoPrint 2.1.0. Instead of using the global key you should create individual <a href="%(url)s" target="_blank" rel="noopener noreferrer">Application Keys</a> for your third party clients. That way they get permissions matching the user account used for key creation and you can also revoke access to one app without having to change the keys for all other apps. It\'s also recommended to create a user account without admin access and use that for third party clients where possible. '
                    ),
                    {
                        url: "https://docs.octoprint.org/en/main/bundledplugins/appkeys.html"
                    }
                ) +
                "</p>";

            return {
                title: title,
                html: html,
                result: result
            };
        };

        self._fromResponse_only_admins = (result, context) => {
            if (result === "ok") return;

            const title = gettext("Only Admin accounts registered");
            const html =
                "<p>" +
                gettext(
                    "Your OctoPrint instance has only Admin accounts registered & active."
                ) +
                "</p><p>" +
                gettext(
                    "For security reasons you might want to create an Operator account to use for your daily workflows like file uploads, printing and so on."
                ) +
                "</p><p>" +
                gettext(
                    "Also think about using a specific user account with minimal permissions for third party clients, e.g. your slicer. It has happened in the past that due to a slicer bug configured OctoPrint API keys were leaked into generated GCODE, and something like that can happen again."
                ) +
                "</p><p>" +
                gettext(
                    "While the likelihood of anyone being able to abuse your account or a leaked API key is pretty small as long as you don't make OctoPrint accessible on the public internet or another hostile network, it's always a good idea to follow best security practices and shrink the attack surface as much as possible, even in local setups."
                ) +
                "</p>";

            return {
                title: title,
                html: html,
                result: result
            };
        };

        self._fromResponse_gtt_unusable = (result, context) => {
            if (result === "ok") return;

            const title = gettext("GCODE Thumbnail Tool unavailable");
            const html =
                "<p>" +
                gettext(
                    "The GCODE Thumbnail Tool, which is used for the native thumbnail support on the local storage, cannot be loaded."
                ) +
                "</p><p>" +
                gettext(
                    'The most likely cause for this are one or more missing OS dependencies for the used image library "Pillow". If you want to fix this, please see the following FAQ entry:'
                ) +
                "</p><p><a href='https://faq.octoprint.org/gtt-unavailable' target='_blank' rel='noopener noreferrer'>How to fix unavailability of GCODE Thumbnail Tool</a></p>";

            return {
                title: title,
                html: html,
                result: result
            };
        };

        self._fromResponse_event_handlers_shell = (result, context) => {
            if (result === "ok") return;

            const title = gettext(
                "System Event Handlers with enabled shell support found"
            );
            const html =
                "<p>" +
                gettext(
                    "OctoPrint has detected handlers with enabled <code>shell</code> support in your event handler configuration, which are a security risk:"
                ) +
                "</p><ul>" +
                (context.implicit > 0
                    ? _.sprintf(
                          gettext(
                              "<li>%(count)d handlers that have not defined <code>shell</code> at all, which up until OctoPrint 2.1.0 will implicitly default to enabling <code>shell</code> support. Check whether you really need <code>shell</code> support for these handlers and if not, explicitly disable <code>shell</code> support.</li>"
                          ),
                          {count: context.implicit}
                      )
                    : "") +
                (context.explicit > 0
                    ? _.sprintf(
                          gettext(
                              "<li>%(count)d handlers that explicitly enable <code>shell</code> mode. Check whether you really need <code>shell</code> support for these handlers and if not, explicitly disable <code>shell</code> support.</li>"
                          ),
                          {count: context.explicit}
                      )
                    : "") +
                "</ul><p>" +
                gettext(
                    "System event handlers with enabled <code>shell</code> support can get abused, e.g. by uploading files with specially crafted file names. This can even lead to code getting executed on your OctoPrint server that you didn't intend to execute. While OctoPrint does its best to sanitize the generated commands to prevent something like this from happening, the past has shown that it is sadly impossible to fully secure this vector as long as <code>shell</code> support stays enabled. Thus <code>shell</code> mode should be avoided at all costs. Only use it if you are <strong>absolutely</strong> sure that only trustworthy people can access your OctoPrint instance in any way."
                ) +
                '</p><p><a href="https://faq.octoprint.org/system-events-shell" rel="noopener noreferrer" target="_blank">' +
                gettext("Read more about this in the FAQ") +
                "</a></p>";

            return {
                title: title,
                html: html,
                result: result
            };
        };

        self.onAllBound = function (allViewModels) {
            const additionalHandlers = {};
            callViewModels(
                allViewModels,
                "getAdditionalHealthCheckHandlers",
                function (getter) {
                    const handlers = getter();
                    _.each(_.keys(handlers), function (key) {
                        additionalHandlers[key] = handlers[key];
                    });
                }
            );
            self.additionalHandlers = additionalHandlers;
        };

        self.onStartup = function () {
            self.healthCheckDialog = $("#plugin_health_check_dialog");
            self.healthCheckDialogContent = $("#plugin_health_check_dialog_content");
        };

        self.onEventConnectivityChanged = function (payload) {
            if (!payload || !payload.new) return;
            self.triggerRequestData();
        };

        self.onEventPluginHealthCheckUpdateHealthcheck = function () {
            self.triggerRequestData();
        };

        self.onUserPermissionsChanged =
            self.onUserLoggedIn =
            self.onUserLoggedOut =
            self.onEventSettingsUpdated =
            self.triggerRequestData =
                (user) => {
                    if (
                        self.loginState.hasPermission(
                            self.access.permissions.PLUGIN_HEALTH_CHECK_CHECK
                        )
                    ) {
                        self.requestData();
                    }
                };

        self._localStorageKey = "plugin.health_check.acked_check_results";
        self._saveAcked = () => {
            const hashes = {};
            self.checkResults().forEach((result) => {
                if (result.acked()) {
                    hashes[result.key] = result.hash;
                }
            });
            saveToLocalStorage(self._localStorageKey, hashes);

            self.unackedCheckResults(
                _.filter(self.checkResults(), (x) => !x.acked()).length > 0
            );

            return hashes;
        };
        self._loadAcked = () => {
            return loadFromLocalStorage(self._localStorageKey);
        };
    }

    OCTOPRINT_VIEWMODELS.push({
        construct: HealthCheckViewModel,
        dependencies: ["loginStateViewModel", "accessViewModel", "settingsViewModel"],
        elements: ["#plugin_health_check_dialog", "#navbar_plugin_health_check"]
    });
});
