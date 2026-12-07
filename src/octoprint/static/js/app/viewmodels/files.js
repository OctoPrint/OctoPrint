$(function () {
    function FilesViewModel(parameters) {
        var self = this;

        self.settingsViewModel = parameters[0];
        self.loginState = parameters[1];
        self.printerState = parameters[2];
        self.slicing = parameters[3];
        self.printerProfiles = parameters[4];
        self.access = parameters[5];

        self.allViewModels = undefined;

        self.filesListVisible = ko.observable(true);
        self.showInternalFilename = ko.observable(true);

        self.isErrorOrClosed = ko.observable(undefined);
        self.isOperational = ko.observable(undefined);
        self.isPrinting = ko.observable(undefined);
        self.isPaused = ko.observable(undefined);
        self.isError = ko.observable(undefined);
        self.isReady = ko.observable(undefined);
        self.isLoading = ko.observable(undefined);
        self.isSdReady = ko.observable(undefined);

        self.searchQuery = ko.observable(undefined);
        self.searchQuery.subscribe(function () {
            self.performSearch();
        });

        self.uploadButton = undefined;

        self.dropOverlay = undefined;
        self.dropZone = undefined;
        self.dropZoneBackground = undefined;
        self.listElement = undefined;

        self.ignoreUpdatedFilesEvent = false;

        self.addingFolder = ko.observable(false);
        self.activeRemovals = ko.observableArray([]);

        self.movingFileOrFolder = ko.observable(false);
        self.moveEntry = ko.observable({name: "", display: "", path: "", origin: ""}); // is there a better way to do this?
        self.moveSource = ko.observable(undefined);
        self.moveSourceFilename = ko.observable(undefined);
        self.moveSourceFilenameInternal = ko.observable(undefined);
        self.moveDestination = ko.observable(undefined);
        self.moveDestinationFilename = ko.observable(undefined);
        self.moveDestinationFilenameInternal = ko.observable(undefined);
        self.moveDestinationExists = ko.observable(true);
        self.moveDestinationFilenameSanitizer = undefined;
        self.moveDestinationFullpath = ko.pureComputed(function () {
            // Join the paths for renaming
            if (self.moveSourceFilename() !== self.moveDestinationFilename()) {
                if (self.moveDestination().endsWith("/")) {
                    return self.moveDestination() + self.moveDestinationFilename();
                } else {
                    return self.moveDestination() + "/" + self.moveDestinationFilename();
                }
            } else {
                return self.moveDestination();
            }
        });

        const performMoveDestinationSanitization = () => {
            if (self.moveDestinationFilenameSanitizer) {
                window.clearTimeout(self.moveDestinationFilenameSanitizer);
                self.moveDestinationFilenameSanitizer = undefined;
            }
            self.moveDestinationFilenameSanitizer = window.setTimeout(() => {
                const storage = self.currentStorage();
                const destinationPath = self.moveDestination();
                const destinationName = self.moveDestinationFilename();

                if (!storage || !destinationPath || !destinationName) return;

                OctoPrint.files
                    .exists(
                        self.currentStorage(),
                        self.moveDestination(),
                        self.moveDestinationFilename()
                    )
                    .done((resp) => {
                        self.moveDestinationFilenameInternal(resp.sanitized_name);
                        self.moveDestinationExists(resp.exists);
                    });
            }, 200);
        };

        self.moveDestinationFilename.subscribe(performMoveDestinationSanitization);
        self.moveDestination.subscribe(performMoveDestinationSanitization);

        self.moveError = ko.observable("");
        self.moveErrorText = ko.pureComputed(() => {
            if (
                self.moveDestinationExists() &&
                self.moveDestinationFilenameInternal() !==
                    self.moveSourceFilenameInternal()
            ) {
                return gettext("Destination already exists!");
            } else {
                return self.moveError();
            }
        });
        self.moveButtonText = ko.pureComputed(function () {
            if (self.moveSource() === self.moveDestination()) {
                return gettext("Rename");
            } else {
                // Moving, but maybe also renaming
                if (self.moveSourceFilename() !== self.moveDestinationFilename()) {
                    return gettext("Move & Rename");
                } else return gettext("Move");
            }
        });
        self.moveButtonEnabled = ko.pureComputed(() => {
            return (
                (self.moveSource() !== self.moveDestination() ||
                    self.moveSourceFilename() !== self.moveDestinationFilename()) &&
                (!self.moveDestinationExists() ||
                    self.moveSourceFilenameInternal() ===
                        self.moveDestinationFilenameInternal()) &&
                !self.movingFileOrFolder()
            );
        });

        self.folderList = ko.pureComputed(() => {
            const storageFiles = self.storageFiles();
            const currentStorage = self.currentStorage();

            if (storageFiles[currentStorage] === undefined) return ["/"];

            const createFolderList = (entries) => {
                let result = [];
                entries.forEach((entry) => {
                    if (entry.type !== "folder") return;
                    result.push("/" + entry.path + "/");

                    if (entry.children) {
                        result = result.concat(createFolderList(entry.children));
                    }
                });
                return result;
            };

            const files = storageFiles[currentStorage].files;
            const folders = createFolderList(files);
            folders.sort();
            return ["/"].concat(folders);
        });

        self.addFolderDialog = undefined;
        self.addFolderName = ko.observable(undefined);
        self.enableAddFolder = ko.pureComputed(function () {
            return (
                self.loginState.hasPermission(self.access.permissions.FILES_UPLOAD) &&
                self.addFolderName() &&
                self.addFolderName().trim() !== "" &&
                !self.addingFolder()
            );
        });

        self.uploadExistsDialog = undefined;
        self.uploadFilename = ko.observable(undefined);

        self.refreshing = ko.observable(false);

        self.storageFiles = ko.observable({});
        self.storageOptions = ko.pureComputed(() => {
            const storageFiles = self.storageFiles();
            const options = {};
            Object.keys(storageFiles).forEach((key) => {
                const storage = storageFiles[key];
                options[key] = {
                    key: storage.key,
                    name: storage.name,
                    capabilities: storage.capabilities,
                    usage: storage.usage
                };
            });
            return options;
        });
        self.allItems = ko.pureComputed(() => {
            const storageFiles = self.storageFiles();
            let files = [];
            Object.keys(storageFiles).forEach((key) => {
                files = files.concat(storageFiles[key].files);
            });
            return files;
        });

        self.storageCapabilities = (storage) => {
            const storageFiles = self.storageFiles();
            if (storageFiles[storage] === undefined) return {};
            return storageFiles[storage].capabilities;
        };
        self.storageUsage = (storage) => {
            const storageFiles = self.storageFiles();
            if (storageFiles[storage] === undefined) return {};
            return storageFiles[storage].usage;
        };
        self.storageCanUpload = (storage) => {
            const capabilities = self.storageCapabilities(storage);
            return (
                !!capabilities.write_file &&
                (!self.isPrinting() || !!capabilities.concurrent_printing)
            );
        };
        self.storageCanAddFolder = (storage) => {
            const capabilities = self.storageCapabilities(storage);
            return (
                !!capabilities.add_folder &&
                (!self.isPrinting() || !!capabilities.concurrent_printing)
            );
        };
        self.storageHasThumbnails = (storage) => {
            const capabilities = self.storageCapabilities(storage);
            return !!capabilities.thumbnails;
        };

        self.currentStorage = ko.observable("local");
        self.currentStorage.subscribe((val) => {
            self.currentPath("");
            self.listHelper.updateItems(self.itemsForStorage(val));
            self.highlightCurrentFile();
            self.evaluateDropzone();
        });
        self.currentStorageUsage = ko.pureComputed(() => {
            const storage = self.currentStorage();
            return self.storageUsage(storage);
        });
        self.currentStorageUsageFree = ko.pureComputed(() => {
            const usage = self.currentStorageUsage();
            if (!usage || usage.free === undefined) return undefined;
            return usage.free;
        });
        self.currentStorageUsageTotal = ko.pureComputed(() => {
            const usage = self.currentStorageUsage();
            if (!usage || usage.total === undefined) return undefined;
            return usage.total;
        });
        self.currentStorageHasUsage = ko.pureComputed(() => {
            return (
                self.currentStorageUsageFree() !== undefined &&
                self.currentStorageUsageTotal() !== undefined
            );
        });
        self.currentStorageCapabilities = ko.pureComputed(() => {
            const storage = self.currentStorage();
            return self.storageCapabilities(storage);
        });
        self.currentStorageCanUpload = ko.pureComputed(() => {
            const storage = self.currentStorage();
            return self.storageCanUpload(storage);
        });
        self.currentStorageCanUpload.subscribe(() => {
            self.evaluateDropzone();
            self.updateButton();
        });
        self.currentStorageCanAddFolder = ko.pureComputed(() => {
            const storage = self.currentStorage();
            return self.storageCanAddFolder(storage);
        });
        self.currentStorageHasThumbnails = ko.pureComputed(() => {
            const storage = self.currentStorage();
            return self.storageHasThumbnails(storage);
        });

        self.freeSpaceString = ko.pureComputed(function () {
            if (!self.currentStorageUsageFree()) return "-";
            return formatSize(self.currentStorageUsageFree());
        });
        self.totalSpaceString = ko.pureComputed(function () {
            if (!self.currentStorageUsageTotal()) return "-";
            return formatSize(self.currentStorageUsageTotal());
        });

        self.diskusageWarning = ko.pureComputed(function () {
            return (
                self.currentStorageUsageFree() !== undefined &&
                self.currentStorageUsageFree() <
                    self.settingsViewModel.server_diskspace_warning()
            );
        });
        self.diskusageCritical = ko.pureComputed(function () {
            return (
                self.currentStorageUsageFree() !== undefined &&
                self.currentStorageUsageFree() <
                    self.settingsViewModel.server_diskspace_critical()
            );
        });
        self.diskusageString = ko.pureComputed(function () {
            if (self.diskusageCritical()) {
                return gettext("Your available free disk space is critically low.");
            } else if (self.diskusageWarning()) {
                return gettext("Your available free disk space is starting to run low.");
            } else {
                return gettext("Your current disk usage.");
            }
        });

        const optionsLocalStorageKey = "gcodeFiles.options";
        self._toLocalStorage = () => {
            saveToLocalStorage(optionsLocalStorageKey, {
                currentPath: self.currentPath()
            });
        };

        self._fromLocalStorage = function () {
            const data = loadFromLocalStorage(optionsLocalStorageKey);
            if (
                data["currentPath"] !== undefined &&
                self.settingsViewModel.feature_rememberFileFolder()
            ) {
                self.currentPath(data["currentPath"]);
            }
        };

        self.currentPath = ko.observable("");
        self.currentPath.subscribe(() => {
            self._toLocalStorage();
        });

        //~~ Lazy folder handling
        //
        // Only the entries of the currently shown folder are requested from the
        // server. Folder contents are loaded the first time they are needed and
        // then cached here until the next full refresh invalidates them.

        self._startupComplete = false;
        self._initialDataPending = false;
        self._folderContents = {};
        self._folderLoads = {};
        self._fullTreeLoaded = {};
        self._fullTreeLoads = {};

        const folderKey = (storage, path) => storage + ":" + (path || "");

        const prepareEntries = (storage, path, entries, recursive) => {
            entries = entries || [];
            _.each(entries, (entry) => {
                if (entry.type !== "folder") return;
                entry.loaded = !!recursive;
                entry.children = entry.children || [];
            });
            self._folderContents[folderKey(storage, path)] = entries;
            return entries;
        };

        self._loadFolder = (storage, path, force) => {
            path = path || "";
            const key = folderKey(storage, path);

            if (!force && self._folderContents[key] !== undefined) {
                return $.Deferred().resolve(self._folderContents[key]).promise();
            }
            if (self._folderLoads[key] !== undefined) {
                return self._folderLoads[key];
            }

            const deferred = $.Deferred();
            self._folderLoads[key] = deferred.promise();
            OctoPrint.files
                .listForLocation(storage, false, {path: path, force: !!force})
                .done((data) => {
                    deferred.resolve(prepareEntries(storage, path, data.files, false));
                })
                .fail((xhr, status, error) => {
                    deferred.reject(xhr, status, error);
                })
                .always(() => {
                    delete self._folderLoads[key];
                });
            return deferred.promise();
        };

        self._loadFullTree = (storage, path) => {
            path = path || "";
            const key = folderKey(storage, path);

            if (self._fullTreeLoaded[key]) {
                return $.Deferred().resolve(self._folderContents[key]).promise();
            }
            if (self._fullTreeLoads[key] !== undefined) {
                return self._fullTreeLoads[key];
            }

            const deferred = $.Deferred();
            self._fullTreeLoads[key] = deferred.promise();
            OctoPrint.files
                .listForLocation(storage, true, {path: path})
                .done((data) => {
                    const entries = prepareEntries(storage, path, data.files, true);

                    if (path === "") {
                        const storageFiles = self.storageFiles();
                        if (storageFiles[storage] !== undefined) {
                            storageFiles[storage].files = entries;
                            self.storageFiles(storageFiles);
                        }
                    }

                    const markLoaded = (nodes) => {
                        _.each(nodes, (node) => {
                            if (node.type !== "folder") return;
                            node.loaded = true;
                            markLoaded(node.children || []);
                        });
                    };
                    markLoaded(entries);

                    self._fullTreeLoaded[key] = true;
                    deferred.resolve(entries);
                })
                .fail((xhr, status, error) => {
                    deferred.reject(xhr, status, error);
                })
                .always(() => {
                    delete self._fullTreeLoads[key];
                });
            return deferred.promise();
        };

        // Hovering a folder for a moment prefetches its contents, so opening
        // it doesn't have to wait for a round trip. A quick pass over the list
        // cancels the pending prefetches again.
        self._preloadDelay = 200;
        self._preloadTimers = {};

        self._schedulePreload = (data) => {
            if (!data || data.type !== "folder" || data.loaded) return;

            const key = folderKey(data.origin, data.path);
            if (self._folderContents[key] !== undefined) return;
            if (self._preloadTimers[key] !== undefined) return;

            self._preloadTimers[key] = window.setTimeout(() => {
                delete self._preloadTimers[key];
                // failures are fine, the folder will be fetched on open
                self._loadFolder(data.origin, data.path, false);
            }, self._preloadDelay);
        };

        self._cancelPreload = (data) => {
            if (!data || data.type !== "folder") return;

            const key = folderKey(data.origin, data.path);
            if (self._preloadTimers[key] !== undefined) {
                window.clearTimeout(self._preloadTimers[key]);
                delete self._preloadTimers[key];
            }
        };

        self._cancelAllPreloads = () => {
            _.each(self._preloadTimers, (timer) => window.clearTimeout(timer));
            self._preloadTimers = {};
        };

        self.uploadProgressText = ko.observable();
        self.uploadProgressPercentage = ko.observable();
        self.uploadProgressActive = ko.observable();

        // list style incl. persistence
        var listStyleStorageKey = "gcodeFiles.currentListStyle";
        var defaultListStyle = "folders_files";
        var saveListStyleToLocalStorage = function () {
            if (initListStyleLocalStorage()) {
                localStorage[listStyleStorageKey] = self.listStyle();
            }
        };
        var loadListStyleFromLocalStorage = function () {
            if (initListStyleLocalStorage()) {
                self.listStyle(localStorage[listStyleStorageKey]);
            }
        };
        var initListStyleLocalStorage = function () {
            if (!Modernizr.localstorage) return false;

            if (localStorage[listStyleStorageKey] !== undefined) return true;

            localStorage[listStyleStorageKey] = defaultListStyle;
            return true;
        };

        self.listStyle = ko.observable(defaultListStyle);
        self.listStyle.subscribe(saveListStyleToLocalStorage);
        loadListStyleFromLocalStorage();

        const recursiveFilter = (data, filter) => {
            if (filter(data)) {
                return true;
            } else if (data.children) {
                return data.children.some((child) => recursiveFilter(child, filter));
            } else {
                return false;
            }
        };

        const isCurrentlySelected = (data) => {
            const selected = self.selectedFile;
            return (
                selected !== undefined &&
                selected.origin === data.origin &&
                selected.path === data.path
            );
        };

        // initialize list helpers
        const listHelperFilters = {
            printed: (data) =>
                recursiveFilter(
                    data,
                    (child) =>
                        isCurrentlySelected(child) ||
                        !(
                            child.prints &&
                            typeof child.prints.success === "number" &&
                            child.prints.success > 0
                        )
                )
        };

        let listHelperExclusiveFilters = [];
        if (SUPPORTED_FILETYPES.length > 1) {
            _.each(SUPPORTED_FILETYPES, function (filetype) {
                listHelperFilters[filetype] = function (data) {
                    return (
                        data["type"] &&
                        (data["type"] === filetype || data["type"] === "folder")
                    );
                };
            });
            listHelperExclusiveFilters.push(SUPPORTED_FILETYPES);
        }

        const sortByName = (a, b) => {
            // sorts ascending
            if (a["display"].toLowerCase() < b["display"].toLowerCase()) return -1;
            if (a["display"].toLowerCase() > b["display"].toLowerCase()) return 1;
            return 0;
        };

        self.listHelper = new ItemListHelper(
            "gcodeFiles",
            {
                name: sortByName,
                upload: (a, b) => {
                    // sorts descending
                    if (a["date"] === undefined && b["date"] === undefined) {
                        return sortByName(a, b);
                    }
                    if (b["date"] === undefined || a["date"] > b["date"]) return -1;
                    if (a["date"] === undefined || a["date"] < b["date"]) return 1;
                    return 0;
                },
                last_printed: (a, b) => {
                    // sorts descending
                    var valA =
                        a.prints && a.prints.last && a.prints.last.date
                            ? a.prints.last.date
                            : "";
                    var valB =
                        b.prints && b.prints.last && b.prints.last.date
                            ? b.prints.last.date
                            : "";

                    if (valA > valB) {
                        return -1;
                    } else if (valA < valB) {
                        return 1;
                    } else {
                        return 0;
                    }
                },
                size: (a, b) => {
                    // sorts descending
                    if (b["size"] === undefined || a["size"] > b["size"]) return -1;
                    if (a["size"] === undefined || a["size"] < b["size"]) return 1;
                    return 0;
                }
            },
            listHelperFilters,
            "name",
            [],
            listHelperExclusiveFilters,
            0
        );
        self.selectedFile = undefined;

        self.availableFiletypes = ko.pureComputed(function () {
            var mapping = {
                model: gettext("Only show model files"),
                machinecode: gettext("Only show machine code files")
            };

            var result = [];
            _.each(SUPPORTED_FILETYPES, function (filetype) {
                if (mapping[filetype]) {
                    result.push({key: filetype, text: mapping[filetype]});
                } else {
                    result.push({
                        key: filetype,
                        text: _.sprintf(gettext("Only show %(type)s files"), {
                            type: _.escape(filetype)
                        })
                    });
                }
            });

            return result;
        });
        self.availableStorages = ko.pureComputed(() => {
            return Object.keys(self.storageFiles());
        });
        self.availableStorages.subscribe((val) => {
            if (val.indexOf(self.currentStorage()) < 0) {
                self.currentStorage("local");
            }
        });

        self.folderDestinations = ko.pureComputed(function () {
            if (self.allItems()) {
                return ko.utils.arrayFilter(self.allItems(), function (item) {
                    return item.type === "folder";
                });
            }
        });
        self.foldersOnlyList = ko.pureComputed(function () {
            var filter = function (data) {
                return data["type"] && data["type"] === "folder";
            };
            return _.filter(self.listHelper.paginatedItems(), filter);
        });

        self.filesOnlyList = ko.pureComputed(function () {
            var filter = function (data) {
                return data["type"] && data["type"] !== "folder";
            };
            return _.filter(self.listHelper.paginatedItems(), filter);
        });

        self.filesAndFolders = ko.pureComputed(function () {
            var style = self.listStyle();
            if (style === "folders_files" || style === "files_folders") {
                var files = self.filesOnlyList();
                var folders = self.foldersOnlyList();

                if (style === "folders_files") {
                    return folders.concat(files);
                } else {
                    return files.concat(folders);
                }
            } else {
                return self.listHelper.paginatedItems();
            }
        });

        self.isLoadActionPossible = ko.pureComputed(function () {
            return (
                self.loginState.hasPermission(self.access.permissions.FILES_SELECT) &&
                self.isOperational() &&
                !self.isPrinting() &&
                !self.isPaused() &&
                !self.isLoading()
            );
        });

        self.isLoadAndPrintActionPossible = ko.pureComputed(function () {
            return (
                self.loginState.hasPermission(self.access.permissions.PRINT) &&
                self.isOperational() &&
                self.isLoadActionPossible()
            );
        });

        self.highlightCurrentFile = function () {
            self.highlightFile(self.selectedFile);
        };

        self.highlightFile = function (file) {
            if (!file || !file.origin || !file.path) {
                self.listHelper.selectNone();
                return;
            }

            var result = self.listHelper.selectItem(function (item) {
                if (item.origin !== file.origin) return false;

                if (item.type === "folder") {
                    return _.startsWith(file.path, item.path + "/");
                } else {
                    return item.path === file.path;
                }
            });
            if (!result) {
                if (log.getLevel() <= log.levels.DEBUG) {
                    log.info(
                        "Couldn't find file " +
                            file.origin +
                            ":" +
                            file.path +
                            " in current items, not selecting"
                    );
                }
                self.listHelper.selectNone();
            }
        };

        self.refreshingThumbnails = ko.observable(false);
        self.refreshThumbnails = function (recursive) {
            if (self.refreshingThumbnails()) return;

            const storage = self.currentStorage();
            if (!self.storageHasThumbnails(storage)) return;

            self.refreshingThumbnails(true);

            OctoPrint.files
                .refreshThumbnails(storage, self.currentPath(), {
                    force: true,
                    recursive: recursive
                })
                .always(() => {
                    self.refreshingThumbnails(false);
                });
        };

        self.fromCurrentData = function (data) {
            self._processStateData(data.state);
            self._processJobData(data.job);
        };

        self.fromHistoryData = function (data) {
            self._processStateData(data.state);
            self._processJobData(data.job);
        };

        self._processStateData = function (data) {
            self.isErrorOrClosed(data.flags.closedOrError);
            self.isOperational(data.flags.operational);
            self.isPaused(data.flags.paused);
            self.isPrinting(data.flags.printing);
            self.isError(data.flags.error);
            self.isReady(data.flags.ready);
            self.isLoading(data.flags.loading);
            self.isSdReady(data.flags.sdReady);
        };

        self._processJobData = function (data) {
            if (!data) return;

            if (
                self.selectedFile &&
                data.file &&
                self.selectedFile.origin === data.file.origin &&
                self.selectedFile.path === data.file.path
            )
                return;

            self.selectedFile = data.file;
            self.highlightFile(data.file);
            self.listHelper.refresh();
        };

        self._otherRequestInProgress = undefined;
        self._filesToFocus = [];
        self._switchToPath = undefined;
        self.requestData = function (params) {
            if (!self.loginState.hasPermission(self.access.permissions.FILES_LIST)) {
                return;
            }

            const focus = params ? params.focus : undefined;
            const switchToPath = params ? params.switchToPath : undefined;
            const force = params ? params.force : false;

            self._filesToFocus =
                self._filesToFocus && self._filesToFocus.length
                    ? self._filesToFocus
                    : focus;
            self._switchToPath = self._switchToPath || switchToPath;

            if (self._otherRequestInProgress !== undefined) {
                return self._otherRequestInProgress;
            }

            self.refreshing(true);

            const promise = OctoPrint.files
                .list(false, force)
                .then(
                    (response) =>
                        self.fromResponse(response, {
                            focus: self._filesToFocus,
                            switchToPath: self._switchToPath,
                            force: force
                        }),
                    (xhr, status, error) => {
                        self._folderContents = {};
                        self._folderLoads = {};
                        self._fullTreeLoaded = {};
                        self._fullTreeLoads = {};
                        self.storageFiles({});
                        self.listHelper.updateItems([]);
                        return $.Deferred().reject(xhr, status, error).promise();
                    }
                )
                .always(function () {
                    self.refreshing(false);
                    self._otherRequestInProgress = undefined;
                    self._filesToFocus = [];
                    self._switchToPath = undefined;
                });

            return (self._otherRequestInProgress = promise);
        };

        // Bulk events (e.g. the analysis backlog finishing one file at a time
        // on startup) must not each trigger a refresh of the file list.
        self._requestDataDebounced = _.debounce(function () {
            // An active search loads the full tree itself and must not have the
            // list ripped out from under it by an unrelated refresh.
            if (self.searchQuery()) return;
            self.requestData();
        }, 3000);

        self.fromResponse = function (response, params) {
            const focus = params ? params.focus || [] : [];
            const switchToPath = params ? params.switchToPath : undefined;
            const force = params ? params.force : false;

            // A full refresh invalidates everything we know about sub folders,
            // they will be fetched again on demand.
            self._cancelAllPreloads();
            self._folderContents = {};
            self._folderLoads = {};
            self._fullTreeLoaded = {};
            self._fullTreeLoads = {};

            self.storageFiles(response);
            _.forOwn(response, (storage, key) => {
                prepareEntries(key, "", (storage && storage.files) || [], false);
            });

            let storage = self.currentStorage();
            let path = self.currentPath();

            if (switchToPath) {
                const separator = switchToPath.indexOf(":");
                if (separator >= 0) {
                    storage = switchToPath.substring(0, separator);
                    path = switchToPath.substring(separator + 1);
                } else {
                    path = switchToPath;
                }
            }

            return self.changeFolderByPath(path, storage, force).done(function () {
                _.each(focus, function (focusItem, index) {
                    // got a file to scroll to
                    var entryElement = self.getEntryElement({
                        path: focusItem.path,
                        origin: focusItem.location
                    });
                    if (entryElement) {
                        // scroll to uploaded element
                        if (index + 1 === focus.length) {
                            self.listElement.scrollTop(entryElement.offsetTop);
                        }

                        // highlight uploaded element
                        var element = $(entryElement);
                        element.on(
                            "webkitAnimationEnd oanimationend msAnimationEnd animationend",
                            function (e) {
                                // remove highlight class again
                                element.removeClass("highlight");
                            }
                        );
                        element.addClass("highlight");
                    }
                });

                if (self.searchQuery() && self.searchQuery().trim() !== "") {
                    // keep an active search working across a refresh
                    self.performSearch();
                }
            });
        };

        self.changeStorage = (key) => {
            if (self.availableStorages().indexOf(key) < 0) return;
            self.currentStorage(key);
        };

        self.itemsForStorage = (key) => {
            const storageFiles = self.storageFiles();
            if (storageFiles[key] === undefined) return [];
            return storageFiles[key].files;
        };

        self.changeFolder = function (data) {
            if (!data) return;

            if (data.loaded && _.isArray(data.children)) {
                // already loaded, e.g. through a recursive search
                self.currentStorage(data.origin);
                self.currentPath(data.path);
                self.listHelper.updateItems(data.children);
                self.highlightCurrentFile();
                return $.Deferred().resolve().promise();
            }

            return self.changeFolderByPath(data.path, data.origin);
        };

        self.navigateUp = function () {
            var path = self.currentPath().split("/");
            path.pop();
            return self.changeFolderByPath(path.join("/"));
        };

        self.changeFolderByPath = function (path, storage, force) {
            storage = storage || self.currentStorage();
            path = path || "";

            const activate = (targetPath) => (entries) => {
                self.currentStorage(storage);
                self.currentPath(targetPath);
                self.listHelper.updateItems(entries);
                self.highlightCurrentFile();
            };

            return self
                ._loadFolder(storage, path, force)
                .then(activate(path), (xhr, status, error) => {
                    if (path !== "") {
                        // the folder vanished, fall back to the storage root
                        return self
                            ._loadFolder(storage, "", force)
                            .then(activate(""))
                            .promise();
                    }
                    return $.Deferred().reject(xhr, status, error).promise();
                });
        };

        self.showAddFolderDialog = function () {
            if (!self.loginState.hasPermission(self.access.permissions.FILES_UPLOAD))
                return;

            if (self.addFolderDialog) {
                self.addFolderName("");
                self.addFolderDialog.modal("show");
            }
        };

        self.addFolder = function () {
            if (!self.loginState.hasPermission(self.access.permissions.FILES_UPLOAD))
                return;

            const name = self.addFolderName();
            const storage = self.currentStorage();

            self.ignoreUpdatedFilesEvent = true;
            self.addingFolder(true);
            OctoPrint.files
                .createFolder(storage, name, self.currentPath())
                .done(function (data) {
                    self.requestData({
                        focus: [
                            {
                                path: data.folder.name,
                                location: data.folder.origin
                            }
                        ]
                    })
                        .done(function () {
                            self.addFolderDialog.modal("hide");
                        })
                        .always(function () {
                            self.addingFolder(false);
                        });
                })
                .fail(function () {
                    self.addingFolder(false);
                })
                .always(function () {
                    self.ignoreUpdatedFilesEvent = false;
                });
        };

        self.removeFolder = function (folder, event) {
            if (!self.loginState.hasPermission(self.access.permissions.FILES_DELETE))
                return;

            if (!folder) {
                return;
            }

            if (folder.type !== "folder") {
                return;
            }

            if (folder.weight > 0 || !folder.loaded) {
                // confirm recursive delete, or any delete of a folder whose
                // contents we haven't loaded yet (it might not be empty)
                var options = {
                    message: _.sprintf(
                        gettext(
                            'You are about to delete the folder "%(folder)s" forever which still contains files and/or sub folders.'
                        ),
                        {folder: _.escape(folder.name)}
                    ),
                    onproceed: function () {
                        self._removeEntry(folder, event);
                    }
                };
                showConfirmationDialog(options);
            } else {
                self._removeEntry(folder, event);
            }
        };

        self.loadFile = (data, printAfterLoad) => {
            if (!self.loginState.hasPermission(self.access.permissions.FILES_SELECT))
                return;

            if (!data) {
                return;
            }

            const proceed = (print) => {
                let prevented = false;

                const callback = (params) => {
                    OctoPrint.files.select(data.origin, data.path, {
                        print: print,
                        params: params
                    });
                };

                callViewModels(self.allViewModels, "onBeforeFileLoad", (method) => {
                    prevented = prevented || method(callback, data) === false;
                });
                if (prevented) {
                    return;
                }

                if (print) {
                    callViewModels(
                        self.allViewModels,
                        "onBeforePrintStart",
                        function (method) {
                            prevented = prevented || method(callback, data) === false;
                        }
                    );
                    if (!prevented) callback();
                } else {
                    callback();
                }
            };

            if (
                printAfterLoad &&
                self.listHelper.isSelectedByMatcher(
                    (item) =>
                        item && item.origin === data.origin && item.path === data.path
                ) &&
                self.enablePrint(data)
            ) {
                // file was already selected, just start the print job
                // self.printerState.print will take care of confirmation, onBeforePrintStart, etc.
                self.printerState.print();
            } else {
                // select file, start print job (if requested and within dimensions)
                const withinPrintDimensions = self.evaluatePrintDimensions(data, true);
                const print = printAfterLoad && withinPrintDimensions;

                if (print && self.settingsViewModel.feature_printStartConfirmation()) {
                    showConfirmationDialog({
                        message: gettext(
                            "This will start a new print job. Please ensure that the print bed is clear."
                        ),
                        question: gettext("Do you want to start the print job now?"),
                        cancel: gettext("No"),
                        proceed: gettext("Yes"),
                        onproceed: function () {
                            proceed(print);
                        },
                        nofade: true
                    });
                } else {
                    proceed(print);
                }
            }
        };

        self.showMoveDialog = function (entry, event) {
            if (!entry) {
                return;
            }

            if (!self.enableMove(entry)) {
                return;
            }

            if (!self.moveDialog) {
                return;
            }

            const show = () => {
                var slashPos = entry.path.lastIndexOf("/");
                var current;
                if (slashPos >= 0) {
                    current = "/" + entry.path.substr(0, slashPos) + "/";
                } else {
                    current = "/";
                }

                self.moveEntry(entry);
                self.moveError("");
                self.moveSource(current);
                self.moveSourceFilename(entry.display);
                self.moveSourceFilenameInternal(entry.name);
                self.moveDestination(current);
                self.moveDestinationFilename(entry.display);
                self.moveDestinationFilenameInternal(entry.name);
                self.moveDestinationExists(true);
                self.moveDialog.modal("show");
            };

            // the destination dropdown needs the complete folder tree, which
            // is not loaded when folders are fetched on demand
            if (!self._fullTreeLoaded[folderKey(entry.origin, "")]) {
                self._loadFullTree(entry.origin, "").always(show);
            } else {
                show();
            }
        };

        self.removeFile = function (file, event) {
            if (!self.loginState.hasPermission(self.access.permissions.FILES_DELETE))
                return;

            if (!file) {
                return;
            }

            if (file.type === "folder") {
                return;
            }

            const proceed = () => {
                self._removeEntry(file, event);
            };
            if (self.settingsViewModel.feature_fileDeleteConfirmation()) {
                const message = _.sprintf(
                    gettext('You are about to delete "%(file)s" forever.'),
                    {file: _.escape(file.name)}
                );
                showConfirmationDialog(message, proceed);
            } else {
                proceed();
            }
        };

        self.sliceFile = function (file) {
            if (!self.loginState.hasPermission(self.access.permissions.SLICE)) return;

            if (!file) {
                return;
            }

            self.slicing.show(file.origin, file.path, true, undefined, {
                display: file.display
            });
        };

        self.initPrinterStorage = function () {
            if (!self.loginState.hasPermission(self.access.permissions.CONTROL)) return;
            OctoPrint.printer.initStorage();
        };
        self.initSdCard = OctoPrintClient.deprecated(
            "FilesViewModel.initSdCard",
            "FilesViewModel.initPrinterStorage",
            self.initPrinterStorage,
            "2.0.0",
            "3.0.0"
        ); // TODO remove in 3.0.0

        self.releasePrinterStorage = function () {
            if (!self.loginState.hasPermission(self.access.permissions.CONTROL)) return;
            OctoPrint.printer.releaseStorage();
        };
        self.releaseSdCard = OctoPrintClient.deprecated(
            "FilesViewModel.releaseSdCard",
            "FilesViewModel.releasePrinterStorage",
            self.releasePrinterStorage,
            "2.0.0",
            "3.0.0"
        ); // TODO remove in 3.0.0

        self.refreshPrinterStorage = function () {
            if (!self.loginState.hasPermission(self.access.permissions.CONTROL)) return;
            OctoPrint.files.listForLocation("printer", true, true);
        };
        self.refreshSdFiles = OctoPrintClient.deprecated(
            "FilesViewModel.refreshSdFiles",
            "FilesViewModel.refreshPrinterStorage",
            self.refreshPrinterStorage,
            "2.0.0",
            "3.0.0"
        ); // TODO remove in 3.0.0

        self.moveFileOrFolder = function (source, destination, storage) {
            storage = storage || self.currentStorage();
            self.movingFileOrFolder(true);
            return OctoPrint.files
                .move(storage, source, destination)
                .done(function () {
                    self.requestData()
                        .done(function () {
                            self.moveDialog.modal("hide");
                        })
                        .always(function () {
                            self.movingFileOrFolder(false);
                        });
                })
                .fail(function () {
                    self.moveError(
                        gettext("Unable to move file or folder") +
                            " " +
                            self.moveEntry().display +
                            " " +
                            gettext("to") +
                            " " +
                            self.moveDestination()
                    );
                    self.movingFileOrFolder(false);
                });
        };

        self._removeEntry = function (entry, event) {
            self.activeRemovals.push(entry.origin + ":" + entry.path);
            var finishActiveRemoval = function () {
                self.activeRemovals(
                    _.filter(self.activeRemovals(), function (e) {
                        return e !== entry.origin + ":" + entry.path;
                    })
                );
            };

            var activateSpinner = function () {},
                finishSpinner = function () {};

            if (event) {
                var element = $(event.currentTarget);
                if (element.length) {
                    var icon = $("i.fa-trash-alt", element);
                    if (icon.length) {
                        activateSpinner = function () {
                            icon.removeClass("far fa-trash-alt").addClass(
                                "fas fa-spinner fa-spin"
                            );
                        };
                        finishSpinner = function () {
                            icon.removeClass("fas fa-spinner fa-spin").addClass(
                                "far fa-trash-alt"
                            );
                        };
                    }
                }
            }

            activateSpinner();

            var deferred = $.Deferred();
            OctoPrint.files
                .delete(entry.origin, entry.path)
                .done(function () {
                    self.requestData()
                        .done(function () {
                            deferred.resolve();
                        })
                        .fail(function () {
                            deferred.reject();
                        });
                })
                .fail(function (data) {
                    deferred.reject();

                    // Notify user
                    var error =
                        "<p>" +
                        gettext(
                            "Could not remove entry. Please check octoprint.log for possible reasons."
                        ) +
                        "</p>";
                    if (data.responseJSON && data.responseJSON.error) {
                        error += pnotifyAdditionalInfo(
                            "<pre>" + _.escape(data.responseJSON.error) + "</pre>"
                        );
                    }
                    new PNotify({
                        title: gettext("Failed to remove entry"),
                        text: error,
                        type: "error",
                        hide: false
                    });
                });

            return deferred.promise().always(function () {
                finishActiveRemoval();
                finishSpinner();
            });
        };

        self.downloadLink = function (data) {
            if (data["refs"] && data["refs"]["download"]) {
                return data["refs"]["download"];
            } else {
                return false;
            }
        };

        self.thumbnailLink = (data) => {
            if (data["refs"] && data["refs"]["thumbnail"]) {
                return data["refs"]["thumbnail"];
            } else {
                return false;
            }
        };
        self.thumbnailsEnabled = ko.pureComputed(() => {
            const settings = self.settingsViewModel.settings;
            return (
                settings &&
                settings.appearance &&
                settings.appearance.thumbnails &&
                settings.appearance.thumbnails.filelistEnabled &&
                settings.appearance.thumbnails.filelistEnabled()
            );
        });
        self.thumbnailsScale = ko.pureComputed(() => {
            const settings = self.settingsViewModel.settings;

            if (
                settings &&
                settings.appearance &&
                settings.appearance.thumbnails &&
                settings.appearance.thumbnails.filelistScale
            ) {
                return settings.appearance.thumbnails.filelistScale();
            } else {
                return 33;
            }
        });
        self.thumbnailsAlignment = ko.pureComputed(() => {
            const settings = self.settingsViewModel.settings;

            if (
                settings &&
                settings.appearance &&
                settings.appearance.thumbnails &&
                settings.appearance.thumbnails.filelistAlignment
            ) {
                return settings.appearance.thumbnails.filelistAlignment();
            } else {
                return "left";
            }
        });
        self.thumbnailsWidth = ko.pureComputed(() => {
            const alignment = self.thumbnailsAlignment();
            if (alignment === "center") {
                const scale = self.thumbnailsScale();
                return `${scale}%`;
            } else {
                return "100%";
            }
        });
        self.thumbnailsContainerWidth = ko.pureComputed(() => {
            const alignment = self.thumbnailsAlignment();
            if (alignment === "center") {
                return "100%";
            } else {
                const scale = self.thumbnailsScale();
                return `${scale}%`;
            }
        });
        self.showThumbnailPreview = (data) => {
            const content = $(self.thumbnailPopover(data));
            showMessageDialog({
                title: gettext("Preview"),
                message: content
            });
        };
        self.thumbnailPopover = (data) => {
            const thumbnail = self.thumbnailLink(data);
            if (!thumbnail) {
                return "<p>" + gettext("No thumbnail!") + "</p>";
            }

            return `<center><img src="${thumbnail}"></center>`;
        };
        self.thumbnailPopoverTrigger = ko.pureComputed(() => {
            const settings = self.settingsViewModel.settings;
            if (
                settings &&
                settings.appearance &&
                settings.appearance.thumbnails &&
                settings.appearance.thumbnails.filelistPreview &&
                settings.appearance.thumbnails.filelistPreview()
            ) {
                return "hover";
            } else {
                return "manual";
            }
        });

        self.contentFlexDirection = ko.pureComputed(() => {
            const alignment = self.thumbnailsAlignment();
            switch (alignment) {
                case "center": {
                    return "column";
                }
                case "left": {
                    return "row";
                }
                case "right": {
                    return "row-reverse";
                }
            }
        });

        self.lastTimePrinted = function (data) {
            if (
                data["prints"] &&
                data["prints"]["last"] &&
                data["prints"]["last"]["date"]
            ) {
                return data["prints"]["last"]["date"];
            } else {
                return "-";
            }
        };

        self.getSuccessClass = function (data) {
            if (!data["prints"] || !data["prints"]["last"]) {
                return "";
            }
            return data["prints"]["last"]["success"] ? "text-success" : "text-error";
        };

        self.templateFor = function (data) {
            return "files_template_" + data.type;
        };

        self.getEntryId = function (data) {
            return "gcode_file_" + md5(data["origin"] + ":" + data["path"]);
        };

        self.getEntryElement = function (data) {
            var entryId = self.getEntryId(data);
            var entryElements = $("#" + entryId);
            if (entryElements && entryElements[0]) {
                return entryElements[0];
            } else {
                return undefined;
            }
        };

        self.enableRemove = function (data) {
            if (!data) return false;
            if (_.contains(self.activeRemovals(), data.origin + ":" + data.path))
                return false;
            if (self.entryIsBusy(data)) return false;

            const storage = data.origin;
            const capabilities = self.storageCapabilities(storage);

            return (
                self.loginState.hasPermission(self.access.permissions.FILES_DELETE) &&
                ((data.type == "folder" && capabilities.remove_folder) ||
                    (data.type != "folder" && capabilities.remove_file))
            );
        };

        self.enableMove = function (data) {
            if (self.entryIsBusy(data)) return false;

            const storage = data.origin;
            const capabilities = self.storageCapabilities(storage);

            return (
                self.loginState.hasAllPermissions(
                    self.access.permissions.FILES_UPLOAD,
                    self.access.permissions.FILES_DELETE
                ) &&
                ((data.type == "folder" && capabilities.move_folder) ||
                    (data.type != "folder" && capabilities.move_file))
            ); // && some way to figure out if there are subfolders;
        };
        self.enableSelect = function (data) {
            return (
                self.isLoadAndPrintActionPossible() && !self.listHelper.isSelected(data)
            );
        };

        self.enablePrint = function (data) {
            return (
                self.loginState.hasPermission(self.access.permissions.PRINT) &&
                self.isOperational() &&
                !(self.isPrinting() || self.isPaused() || self.isLoading())
            );
        };

        self.enableSelectAndPrint = function (data, printAfterSelect) {
            return self.isLoadAndPrintActionPossible();
        };

        self.enableSlicing = function (data) {
            return (
                self.loginState.hasPermission(self.access.permissions.SLICE) &&
                self.slicing.enableSlicingDialog() &&
                self.slicing.enableSlicingDialogForFile(data.name)
            );
        };

        self.entryIsBusy = (data) => {
            if (data.type === "folder") {
                return _.any(self.printerState.busyFiles(), (name) => {
                    return _.startsWith(name, data.origin + ":" + data.path + "/");
                });
            } else {
                return _.contains(
                    self.printerState.busyFiles(),
                    data.origin + ":" + data.path
                );
            }
        };

        self.iconForData = (data) => {
            if (data.type == "folder") {
                return "fa-regular fa-folder";
            } else if (data.type == "machinecode") {
                return "fa-regular fa-file-lines";
            } else if (data.type == "model") {
                return "fa-regular fa-file-image";
            } else {
                return "fa-regular fa-file";
            }
        };

        self.enableAdditionalData = function (data) {
            return data["gcodeAnalysis"] || (data["prints"] && data["prints"]["last"]);
        };

        self.toggleAdditionalData = function (data) {
            var entryElement = self.getEntryElement(data);
            if (!entryElement) return;

            var additionalInfo = $(".additionalInfo", entryElement);
            additionalInfo.slideToggle("fast", function () {
                $(".toggleAdditionalData i", entryElement).toggleClass(
                    "fa-chevron-down fa-chevron-up"
                );
            });
        };

        self.getAdditionalData = function (data) {
            var output = "";
            if (data["user"]) {
                output += gettext("Uploaded by") + ": " + _.escape(data["user"]) + "<br>";
            }
            if (data["gcodeAnalysis"]) {
                if (
                    data["gcodeAnalysis"]["_empty"] ||
                    (data["gcodeAnalysis"]["dimensions"] &&
                        data["gcodeAnalysis"]["dimensions"]["width"] === 0 &&
                        data["gcodeAnalysis"]["dimensions"]["depth"] === 0 &&
                        data["gcodeAnalysis"]["dimensions"]["height"] === 0)
                ) {
                    output += gettext("Model contains no extrusion.<br>");
                } else if (data["gcodeAnalysis"]["dimensions"]) {
                    var dimensions = data["gcodeAnalysis"]["dimensions"];
                    output +=
                        gettext("Model size") +
                        ": " +
                        _.sprintf(
                            "%(width).2fmm (X) &times; %(depth).2fmm (Y) &times; %(height).2fmm (Z)",
                            dimensions
                        );
                    output += "<br>";
                }

                if (
                    data["gcodeAnalysis"]["filament"] &&
                    typeof data["gcodeAnalysis"]["filament"] === "object"
                ) {
                    var filament = data["gcodeAnalysis"]["filament"];
                    if (_.keys(filament).length === 1) {
                        output +=
                            gettext("Filament") +
                            ": " +
                            formatFilament(data["gcodeAnalysis"]["filament"]["tool0"]) +
                            "<br>";
                    } else if (_.keys(filament).length > 1) {
                        _.each(filament, function (f, k) {
                            if (
                                !_.startsWith(k, "tool") ||
                                !f ||
                                !f.hasOwnProperty("length") ||
                                f["length"] <= 0
                            )
                                return;
                            output +=
                                gettext("Filament") +
                                " (" +
                                gettext("Tool") +
                                " " +
                                k.substr("tool".length) +
                                "): " +
                                formatFilament(f) +
                                "<br>";
                        });
                    }
                }

                output +=
                    gettext("Estimated print time") +
                    ": " +
                    (self.settingsViewModel.appearance_fuzzyTimes()
                        ? formatFuzzyPrintTime(
                              data["gcodeAnalysis"]["estimatedPrintTime"]
                          )
                        : formatDuration(data["gcodeAnalysis"]["estimatedPrintTime"])) +
                    "<br>";
            }
            if (data["prints"] && data["prints"]["last"]) {
                output +=
                    gettext("Last printed") +
                    ": " +
                    formatTimeAgo(data["prints"]["last"]["date"]) +
                    "<br>";
                if (data["prints"]["last"]["printTime"]) {
                    output +=
                        gettext("Last print time") +
                        ": " +
                        formatDuration(data["prints"]["last"]["printTime"]);
                }
            }
            return output;
        };

        self.evaluatePrintDimensions = function (data, notify) {
            if (!self.settingsViewModel.feature_modelSizeDetection()) {
                return true;
            }

            var analysis = data["gcodeAnalysis"];
            if (!analysis) {
                return true;
            }

            var printingArea = data["gcodeAnalysis"]["printingArea"];
            if (!printingArea) {
                return true;
            }

            var travelArea = data["gcodeAnalysis"]["travelArea"];
            if (!travelArea) {
                return true;
            }

            var printerProfile = self.printerProfiles.currentProfileData();
            if (!printerProfile) {
                return true;
            }

            var volumeInfo = printerProfile.volume;
            if (!volumeInfo) {
                return true;
            }

            // set print volume boundaries
            var boundaries;
            if (_.isPlainObject(volumeInfo.custom_box)) {
                boundaries = {
                    minX: volumeInfo.custom_box.x_min(),
                    minY: volumeInfo.custom_box.y_min(),
                    minZ: volumeInfo.custom_box.z_min(),
                    maxX: volumeInfo.custom_box.x_max(),
                    maxY: volumeInfo.custom_box.y_max(),
                    maxZ: volumeInfo.custom_box.z_max()
                };
            } else {
                boundaries = {
                    minX: 0,
                    maxX: volumeInfo.width(),
                    minY: 0,
                    maxY: volumeInfo.depth(),
                    minZ: 0,
                    maxZ: volumeInfo.height()
                };
                if (volumeInfo.origin() === "center") {
                    boundaries["maxX"] = volumeInfo.width() / 2;
                    boundaries["minX"] = -1 * boundaries["maxX"];
                    boundaries["maxY"] = volumeInfo.depth() / 2;
                    boundaries["minY"] = -1 * boundaries["maxY"];
                }
            }

            var info = "";
            var objectFits = true;
            var travelFits = true;

            function _area_exceeds_boundaries(ax, area) {
                return (
                    area["min" + ax] < boundaries["min" + ax] ||
                    area["max" + ax] > boundaries["max" + ax]
                );
            }

            function _exceed_warning(culprit, dimension) {
                return _.sprintf(
                    gettext("%(culprit)s exceeds print volume in %(dimension)s.<br>"),
                    {culprit: culprit, dimension: dimension}
                );
            }

            // check if printing area exceeds boundaries
            if (_area_exceeds_boundaries("X", printingArea)) {
                info += _exceed_warning(gettext("Object"), gettext("width"));
                objectFits = false;
            }
            if (_area_exceeds_boundaries("Y", printingArea)) {
                info += _exceed_warning(gettext("Object"), gettext("depth"));
                objectFits = false;
            }
            if (_area_exceeds_boundaries("Z", printingArea)) {
                info += _exceed_warning(gettext("Object"), gettext("height"));
                objectFits = false;
            }

            // check if travel area exceeds boundaries
            if (_area_exceeds_boundaries("X", travelArea)) {
                info += _exceed_warning(gettext("Travel"), gettext("width"));
                travelFits = false;
            }
            if (_area_exceeds_boundaries("Y", travelArea)) {
                info += _exceed_warning(gettext("Travel"), gettext("depth"));
                travelFits = false;
            }
            if (_area_exceeds_boundaries("Z", travelArea)) {
                info += _exceed_warning(gettext("Travel"), gettext("height"));
                travelFits = false;
            }

            if (travelFits && objectFits) {
                return true;
            } else {
                // model not within bounds, we need to prepare a warning
                if (notify) {
                    var formatData = {
                        name: _.escape(data.name),
                        profile: boundaries,
                        object: printingArea,
                        travel: travelArea,
                        culprit: !objectFits ? "Object" : "Travel area"
                    };

                    info += _.sprintf(
                        gettext(
                            "Travel area: (%(travel.minX).2f, %(travel.minY).2f, %(travel.minZ).2f) &times; (%(travel.maxX).2f, %(travel.maxY).2f, %(travel.maxZ).2f)"
                        ),
                        formatData
                    );
                    info += "<br>";
                    info += _.sprintf(
                        gettext(
                            "Object's bounding box: (%(object.minX).2f, %(object.minY).2f, %(object.minZ).2f) &times; (%(object.maxX).2f, %(object.maxY).2f, %(object.maxZ).2f)"
                        ),
                        formatData
                    );
                    info += "<br>";
                    info += _.sprintf(
                        gettext(
                            "Print volume: (%(profile.minX).2f, %(profile.minY).2f, %(profile.minZ).2f) &times; (%(profile.maxX).2f, %(profile.maxY).2f, %(profile.maxZ).2f)"
                        ),
                        formatData
                    );

                    // prepare a warning message
                    var warning =
                        "<p>" +
                        _.sprintf(
                            gettext(
                                "%(culprit)s in %(name)s exceeds the print volume of the currently selected printer profile, be careful when printing this."
                            ),
                            formatData
                        ) +
                        "</p>";

                    warning += pnotifyAdditionalInfo(info);

                    warning +=
                        '<p><small>You can disable this check via Settings &gt; Features &gt; "Enable model size detection [...]"</small></p>';

                    //warn user
                    new PNotify({
                        title: _.sprintf(
                            gettext("%(culprit)s exceeds print volume"),
                            formatData
                        ),
                        text: warning,
                        type: "warning",
                        hide: false
                    });
                }
                return false;
            }
        };

        self.clearSearchQuery = function () {
            self.searchQuery("");
        };

        self.performSearch = function (e) {
            var query = self.searchQuery();
            if (query !== undefined && query.trim() !== "") {
                query = query.toLocaleLowerCase();

                let user = null;

                const parts = query.split(" ");
                // first or last part is a user: filter, apply it and adjust the query
                if (parts[0].startsWith("user:")) {
                    // first part is a user: filter
                    user = parts[0].substring("user:".length);
                    query = query.substring(parts[0].length).trim();
                }
                if (parts.length > 1 && parts[parts.length - 1].startsWith("user:")) {
                    // last part is a user: filter
                    user = parts[parts.length - 1].substring("user:".length);
                    query = query
                        .substring(0, query.length - parts[parts.length - 1].length - 1)
                        .trim();
                }

                const recursiveSearch = (entry) => {
                    if (entry === undefined) {
                        return false;
                    }

                    const success =
                        (user === null || entry["user"] === user) &&
                        ((entry["display"] &&
                            entry["display"].toLocaleLowerCase().indexOf(query) > -1) ||
                            entry["name"].toLocaleLowerCase().indexOf(query) > -1);
                    if (!success && entry["type"] === "folder" && entry["children"]) {
                        return _.any(entry["children"], recursiveSearch);
                    }

                    return success;
                };

                const applySearch = () => {
                    self.listHelper.changeSearchFunction(recursiveSearch);
                };

                // Search recurses into sub folders, so make sure the whole tree
                // below the current folder has been fetched first.
                const storage = self.currentStorage();
                const path = self.currentPath() || "";
                const key = folderKey(storage, path);
                if (!self._fullTreeLoaded[key]) {
                    const queryAtStart = self.searchQuery();
                    self._loadFullTree(storage, path)
                        .done(function (entries) {
                            // ignore the result if the search term or the
                            // current folder changed meanwhile
                            if (
                                self.searchQuery() !== queryAtStart ||
                                self.currentPath() !== path ||
                                self.currentStorage() !== storage
                            ) {
                                return;
                            }
                            self.listHelper.updateItems(entries);
                            applySearch();
                        })
                        .fail(applySearch);
                } else {
                    applySearch();
                }
            } else {
                self.listHelper.resetSearch();
            }

            return false;
        };

        self.elementByPath = (path, root) => {
            return self.elementByPathAndStorage(path, "local", root);
        };

        self.elementByPathAndStorage = function (path, storage, root) {
            root = root || {children: self.itemsForStorage(storage)};

            var recursiveSearch = function (location, element) {
                if (location.length === 0) {
                    return element;
                }

                if (!element.hasOwnProperty("children") || !element.children) {
                    return undefined;
                }

                var name = location.shift();
                for (var i = 0; i < element.children.length; i++) {
                    if (name === element.children[i].name) {
                        return recursiveSearch(location, element.children[i]);
                    }
                }

                return undefined;
            };

            return recursiveSearch(path.split("/"), root);
        };

        self.updateButton = function () {
            if (
                self.loginState.hasPermission(self.access.permissions.FILES_UPLOAD) &&
                self.currentStorageCanUpload()
            ) {
                self.uploadButton().fileupload("enable");
            } else {
                self.uploadButton().fileupload("disable");
            }
        };

        self.evaluateDropzone = () => {
            const enable =
                self.loginState.hasPermission(self.access.permissions.FILES_UPLOAD) &&
                self.currentStorageCanUpload();
            self._setDropzone(enable);
        };

        self.onUserPermissionsChanged =
            self.onUserLoggedIn =
            self.onUserLoggedOut =
                function () {
                    self.updateButton();
                    self._fromLocalStorage();

                    // The initial file list is fetched once the UI has been
                    // bound (see onStartupComplete) so it doesn't compete with
                    // the settings request that gates the whole startup.
                    if (self._startupComplete) {
                        self.requestData();
                    } else {
                        self._initialDataPending = true;
                    }
                };

        self.onStartup = function () {
            $(".accordion-toggle[data-target='#files']").click(function () {
                var files = $("#files");
                if (files.hasClass("in")) {
                    files.removeClass("overflow_visible");
                    self.filesListVisible(false);
                } else {
                    setTimeout(function () {
                        files.addClass("overflow_visible");
                        self.filesListVisible(true);
                    }, 100);
                }
            });

            self.listElement = $("#files").find(".scroll-wrapper");
            self.listElement.on("mouseenter", ".entry.folder", function () {
                self._schedulePreload(ko.dataFor(this));
            });
            self.listElement.on("mouseleave", ".entry.folder", function () {
                self._cancelPreload(ko.dataFor(this));
            });

            self.moveDialog = $("#move_file_or_folder_dialog");
            self.addFolderDialog = $("#add_folder_dialog");
            self.addFolderDialog.on("shown", function () {
                $("input", self.addFolderDialog).focus();
            });
            $("form", self.addFolderDialog).on("submit", function (e) {
                e.preventDefault();
                if (self.enableAddFolder()) {
                    self.addFolder();
                }
            });

            self.uploadExistsDialog = $("#upload_exists_dialog");
            self.uploadExistsDialog.on("shown", () => {
                self._uploadExistsOpen = true;
            });
            self.uploadExistsDialog.on("hidden", () => {
                self._uploadExistsOpen = false;
            });

            //~~ Gcode upload

            // Must re-query the DOM element on each call because jQuery File Upload
            // clones and replaces the file input after every file selection
            //
            // See https://github.com/blueimp/jQuery-File-Upload/wiki/Frequently-Asked-Questions#why-is-the-file-input-field-cloned-and-replaced-after-each-selection
            self.uploadButton = () => $("#gcode_upload");

            self.dropOverlay = $("#drop_overlay");
            self.dropZone = $("#drop");
            self.dropZoneBackground = $("#drop_background");

            self.dropOverlay.on("drop", self._forceEndDragNDrop);

            self.loginState.currentUser.subscribe(self.evaluateDropzone);
            self.printerState.isSdReady.subscribe(self.evaluateDropzone);
            self.isPrinting.subscribe(self.evaluateDropzone);
            self.evaluateDropzone();
        };

        self.onEventUpdatedFiles = function (payload) {
            if (self.ignoreUpdatedFilesEvent) {
                return;
            }

            if (payload.type !== "printables") {
                return;
            }

            self._requestDataDebounced();
        };

        self.onEventSlicingStarted = function (payload) {
            self.uploadProgressActive(true);
            self.uploadProgressPercentage(100);
            if (payload.progressAvailable) {
                self.uploadProgressPercentage(0);
                self.uploadProgressText(
                    _.sprintf(gettext("Slicing ... (%(percentage)d%%)"), {percentage: 0})
                );
            } else {
                self.uploadProgressText(gettext("Slicing ..."));
            }
        };

        self.onSlicingProgress = function (slicer, modelPath, machinecodePath, progress) {
            self.uploadProgressText(
                _.sprintf(gettext("Slicing ... (%(percentage)d%%)"), {
                    percentage: Math.round(progress)
                })
            );
            self.uploadProgressPercentage(Math.round(progress));
        };

        self.onEventSlicingCancelled = function (payload) {
            self.uploadProgressActive(false);
            self.uploadProgressText("");
            self.uploadProgressPercentage(0);
        };

        self.onEventSlicingDone = function (payload) {
            self.uploadProgressActive(false);
            self.uploadProgressText("");
            self.uploadProgressPercentage(0);

            new PNotify({
                title: gettext("Slicing done"),
                text: _.sprintf(
                    gettext("Sliced %(stl)s to %(gcode)s, took %(time).2f seconds"),
                    {
                        stl: _.escape(payload.stl),
                        gcode: _.escape(payload.gcode),
                        time: payload.time
                    }
                ),
                type: "success"
            });

            self.requestData();
        };

        self.onEventSlicingFailed = function (payload) {
            self.uploadProgressActive(false);
            self.uploadProgressText("");
            self.uploadProgressPercentage(0);

            var html = _.sprintf(
                gettext("Could not slice %(stl)s to %(gcode)s: %(reason)s"),
                {
                    stl: _.escape(payload.stl),
                    gcode: _.escape(payload.gcode),
                    reason: _.escape(payload.reason)
                }
            );
            new PNotify({
                title: gettext("Slicing failed"),
                text: html,
                type: "error",
                hide: false
            });
        };

        self.onEventMetadataAnalysisFinished = function (payload) {
            self._requestDataDebounced();
        };

        self.onEventMetadataStatisticsUpdated = function (payload) {
            self._requestDataDebounced();
        };

        self.onEventTransferStarted = function (payload) {
            self.uploadProgressActive(true);
            self.uploadProgressPercentage(100);
            self.uploadProgressText(gettext("Streaming ..."));
        };

        self.onEventTransferDone = function (payload) {
            self.uploadProgressActive(false);
            self.uploadProgressText("");
            self.uploadProgressPercentage(0);

            new PNotify({
                title: gettext("Streaming done"),
                text: _.sprintf(
                    gettext(
                        "Streamed %(remote)s to printer storage, took %(time).2f seconds"
                    ),
                    {
                        remote: _.escape(payload.remote),
                        time: payload.time
                    }
                ),
                type: "success"
            });

            self.requestData({focus: [{location: "printer", path: payload.remote}]});
        };

        self.onEventTransferFailed = function (payload) {
            self.uploadProgressActive(false);
            self.uploadProgressText("");
            self.uploadProgressPercentage(0);

            new PNotify({
                title: gettext("Streaming failed"),
                text: _.sprintf(
                    gettext("Did not finish streaming %(remote)s to printer storage"),
                    {remote: _.escape(payload.remote)}
                ),
                type: "error"
            });

            self.requestData();
        };

        self._setDropzone = (enable) => {
            const button = self.uploadButton();
            const storage = self.currentStorage();

            if (button === undefined) return;
            if (
                button.attr("data-storage") == storage &&
                button.attr("data-dropenabled") == "" + enable
            )
                return;

            // FIXME update options instead of re-init
            button.fileupload({
                url: API_BASEURL + "files/" + storage,
                dataType: "json",
                dropZone: enable ? self.dropZone : null,
                sequentialUploads: true,
                drop: (e, data) => {},
                add: (e, data) => {
                    self._handleUploadAdd(self.currentStorage(), data);
                },
                submit: self._handleUploadStart,
                done: self._handleUploadDone,
                fail: self._handleUploadFail,
                stop: self._handleUploadStop,
                progressall: self._handleUploadProgress
            });
            button.attr("data-storage", storage).attr("data-dropenabled", "" + enable);
        };

        self._dragNDropEnabled = false;
        self._enableDragNDrop = () => {
            if (!self.settingsViewModel.feature_enableDragDropUpload()) return;

            if (self._dragNDropEnabled) return;
            self._dragNDropEnabled = true;

            $(document).bind("dragenter", self._handleDragEnter);
            $(document).bind("dragleave", self._handleDragLeave);
            log.debug("Enabled drag-n-drop");
        };

        self._disableDragNDrop = () => {
            if (!self._dragNDropEnabled) return;
            self._dragNDropEnabled = false;

            $(document).unbind("dragenter", self._handleDragEnter);
            $(document).unbind("dragleave", self._handleDragLeave);
            log.debug("Disabled drag-n-drop");
        };

        self._setProgressBar = function (percentage, text, active) {
            self.uploadProgressText(text);
            self.uploadProgressPercentage(percentage);
            self.uploadProgressActive(active);
        };

        self._uploadExistsQueue = []; // Files will be in this queue if their test fails and something needs to be done
        self._uploadExistsOpen = false;

        self._processUploadQueue = function () {
            if (!self._uploadExistsQueue.length > 0 || self._uploadExistsOpen) return;

            const hideAndSubmit = function (data) {
                self.uploadExistsDialog.modal("hide");
                data.submit();
                // Recursively move on to process the queue every time a dialog is closed
                if (self._uploadExistsQueue.length > 0) {
                    self._processUploadQueue();
                }
            };

            // Collect an item from the queue that needs an overwrite dialog
            const {data, response, path, storage, fileSizeTooBig} =
                self._uploadExistsQueue.shift();
            const file = data.files[0];

            const formData = {};
            if (path !== "") {
                formData.path = path;
            }

            // Build and show a dialog
            $("h3", self.uploadExistsDialog).text(
                _.sprintf(gettext("File already exists: %(name)s"), {
                    name: file.name
                })
            );
            $("span.existing_size", self.uploadExistsDialog).text(
                response.size ? formatSize(response.size) : "unknown"
            );
            $("span.existing_date", self.uploadExistsDialog).text(
                response.date
                    ? new Date(response.date * 1000).toLocaleString()
                    : "unknown"
            );
            $("span.new_size", self.uploadExistsDialog).text(formatSize(file.size));
            $("span.new_date", self.uploadExistsDialog).text(
                new Date(file.lastModified).toLocaleString()
            );
            $("p, form, .file_data", self.uploadExistsDialog).toggle(!fileSizeTooBig);
            $("span.not_enough_space", self.uploadExistsDialog).toggle(fileSizeTooBig);
            $("input", self.uploadExistsDialog)
                .val("")
                .prop("placeholder", response.suggestion || "");
            $("a.upload-rename", self.uploadExistsDialog)
                .toggle(!fileSizeTooBig)
                .prop("disabled", false)
                .off("click")
                .on("click", function () {
                    var newName = $("input", self.uploadExistsDialog).val();
                    if (newName === "") newName = response.suggestion;

                    if (!newName) return;

                    OctoPrint.files.exists(storage, path, newName).done(function (r) {
                        if (r.exists) {
                            $(".control-group", self.uploadExistsDialog).addClass(
                                "error"
                            );
                            $(".help-block", self.uploadExistsDialog).show();
                        } else {
                            $(".control-group", self.uploadExistsDialog).removeClass(
                                "error"
                            );
                            $(".help-block", self.uploadExistsDialog).hide();

                            formData.filename = newName;
                            formData.noOverwrite = true;
                            data.formData = formData;

                            hideAndSubmit(data);
                        }
                    });
                });
            if (self.loginState.hasPermission(self.access.permissions.FILES_DELETE)) {
                $("a.upload-overwrite", self.uploadExistsDialog)
                    .off("click")
                    .show()
                    .on("click", function () {
                        data.formData = formData;
                        hideAndSubmit(data);
                    });
            } else {
                $("a.upload-overwrite", self.uploadExistsDialog).hide();
            }

            self.uploadExistsDialog.modal("show");
        };

        self._handleUploadAdd = (storage, data) => {
            var file = data.files[0];
            var path = self.currentPath();
            var fileSizeTooBig = file.size > self.currentStorageUsageFree();

            var formData = {};
            if (path !== "") {
                formData.path = path;
            }

            if (self.settingsViewModel.feature_uploadOverwriteConfirmation()) {
                OctoPrint.files
                    .exists(storage, path, file.name)
                    .done(function (response) {
                        if (response.exists) {
                            const queueEntry = {
                                data,
                                response,
                                path,
                                storage,
                                fileSizeTooBig
                            };
                            self._uploadExistsQueue.push(queueEntry);
                            // Start processing queue - if already processing, this will do nothing
                            self._processUploadQueue();
                        } else {
                            data.formData = formData;
                            data.submit();
                        }
                    });
            } else {
                if (fileSizeTooBig) {
                    var error =
                        "<p>" +
                        gettext(
                            "Could not upload the file. There is not enough disk space remaining."
                        ) +
                        "</p>";

                    error +=
                        "<pre>" +
                        _.sprintf(gettext("Free Space: %(freespace)s"), {
                            freespace: self.freeSpaceString()
                        }) +
                        "<br>" +
                        _.sprintf(gettext("File Size: %(filesize)s"), {
                            filesize: formatSize(file.size)
                        }) +
                        "</pre>";

                    new PNotify({
                        title: "Upload failed",
                        text: error,
                        type: "error",
                        hide: false
                    });
                } else {
                    data.formData = formData;
                    data.submit();
                }
            }
        };

        self._handleUploadStart = function (e, data) {
            self.ignoreUpdatedFilesEvent = true;
            return true;
        };

        self._handleUploadDone = function (e, data) {
            const focus = {
                location: data.result.file.origin,
                path: data.result.file.path
            };
            if (!self._filesToFocus) {
                self._filesToFocus = [];
            }
            self._filesToFocus.push(focus);

            if (focus && _.endsWith(focus.path.toLowerCase(), ".stl")) {
                self.slicing.show(focus.location, focus.path);
            }
        };

        self._handleUploadStop = function (e, data) {
            var reset = function () {
                self.ignoreUpdatedFilesEvent = false;
                self._setProgressBar(0, "", false);
            };

            if (self._filesToFocus && self._filesToFocus.length > 0) {
                // Only refresh the list if there were files uploaded successfully
                self._setProgressBar(100, gettext("Refreshing list ..."), true);
                self.requestData({focus: self._filesToFocus}).always(function () {
                    reset();
                });
            } else {
                reset();
            }
        };

        self._handleUploadFail = function (e, data) {
            var extensions = _.map(SUPPORTED_EXTENSIONS, function (extension) {
                return extension.toLowerCase();
            }).sort();
            extensions = extensions.join(", ");

            var error = "<p><pre>" + _.escape(data.files[0].name) + "</pre></p><p>";
            switch (data.jqXHR.status) {
                case 409:
                    // already printing or otherwise busy
                    if (e.target.id === "gcode_upload_sd") {
                        error += gettext(
                            "Could not upload the file to the printer's SD. Make sure the SD is initialized and the printer is not busy with a print already."
                        );
                    } else {
                        error += gettext(
                            "Could not upload the file, overwrite not possible. Make sure it is not already printing and that you have allowed overwriting."
                        );
                    }
                    break;

                case 415:
                    // unknown file type
                    error += _.sprintf(
                        gettext(
                            "Could not upload the file. Make sure that it is a readable, valid file with one of these extensions: %(extensions)s"
                        ),
                        {extensions: _.escape(extensions)}
                    );
                    break;

                default:
                    // any other kind of error
                    error += gettext(
                        "Could not upload the file. Please check octoprint.log for possible reasons."
                    );
                    break;
            }
            error += "</p>";

            if (data.jqXHR.responseJSON && data.jqXHR.responseJSON.error) {
                error += pnotifyAdditionalInfo(
                    "<pre>" + _.escape(data.jqXHR.responseJSON.error) + "</pre>"
                );
            }
            new PNotify({
                title: "Upload failed",
                text: error,
                type: "error",
                hide: false
            });
        };

        self._handleUploadProgress = function (e, data) {
            var progress = parseInt((data.loaded / data.total) * 100, 10);
            var uploaded = progress >= 100;

            self._setProgressBar(
                progress,
                uploaded ? gettext("Saving ...") : gettext("Uploading ..."),
                uploaded
            );
        };

        self._dragNDropTarget = null;
        self._dragNDropFFTimeout = undefined;
        self._dragNDropFFTimeoutDelay = 100;
        self._forceEndDragNDrop = function () {
            self.dropOverlay.removeClass("in");
            if (self.dropZone) self.dropZoneBackground.removeClass("hover");
            self._dragNDropTarget = null;
        };

        self._handleDragLeave = function (e) {
            if (e.target !== self._dragNDropTarget) return;
            self._forceEndDragNDrop();
        };

        self._handleDragEnter = function (e) {
            if (!self.settingsViewModel.feature_enableDragDropUpload()) {
                return;
            }

            const draggedFiles = Array.from(e.originalEvent.dataTransfer.items).filter(
                (item) => item.kind === "file"
            );

            // Now, on every sane browser, we can just check if we have dragged files,
            // but Safari wants to be special and doesn't give us that info so we
            // just assume we have files, even if that means we might show the overlay
            // when we shouldn't. To anyone annoyed by this, blame Apple. See #5004
            if (!draggedFiles.length && !OctoPrint.coreui.browser.safari) {
                return;
            }

            self.dropOverlay.addClass("in");

            var found = false;
            var node = e.target;
            do {
                if (self.dropZone && node === self.dropZone[0]) {
                    found = true;
                    break;
                }
                node = node.parentNode;
            } while (node !== null);

            if (found) {
                self.dropZoneBackground.addClass("hover");
            } else {
                self.dropZoneBackground.removeClass("hover");
            }
            self._dragNDropTarget = e.target;
            self._dragNDropLastOver = Date.now();
        };

        self.onServerConnect = self.onServerReconnect = function (payload) {
            self._enableDragNDrop();
            if (self._startupComplete) {
                self.requestData();
            } else {
                self._initialDataPending = true;
            }
        };

        self.onServerDisconnect = function (payload) {
            self._disableDragNDrop();
        };

        self.onBeforeBinding = function () {
            self.showInternalFilename(
                self.settingsViewModel.settings.appearance.showInternalFilename()
            );
        };

        self.onAllBound = function (allViewModels) {
            self.allViewModels = allViewModels;
        };

        self.onStartupComplete = () => {
            self.showInternalFilename(
                self.settingsViewModel.settings.appearance.showInternalFilename()
            );
            self.settingsViewModel.settings.appearance.showInternalFilename.subscribe(
                (value) => {
                    self.showInternalFilename(value);
                }
            );

            self._enableDragNDrop();
            self.settingsViewModel.settings.feature.enableDragDropUpload.subscribe(
                (value) => {
                    if (value) {
                        self._enableDragNDrop();
                    } else {
                        self._disableDragNDrop();
                    }
                }
            );

            // Now that the UI is up, load the file list. Deferring it keeps it
            // from competing with the settings request that gates startup.
            self._startupComplete = true;
            self._fromLocalStorage();
            if (self._initialDataPending) {
                self._initialDataPending = false;
                self.requestData();
            }
        };
    }

    OCTOPRINT_VIEWMODELS.push({
        construct: FilesViewModel,
        name: "filesViewModel",
        additionalNames: ["gcodeFilesViewModel"],
        dependencies: [
            "settingsViewModel",
            "loginStateViewModel",
            "printerStateViewModel",
            "slicingViewModel",
            "printerProfilesViewModel",
            "accessViewModel"
        ],
        elements: [
            "#files_wrapper",
            "#add_folder_dialog",
            "#move_file_or_folder_dialog",
            "#upload_exists_dialog"
        ]
    });
});
