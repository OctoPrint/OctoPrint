QUnit.test.each(
    "getParsedBaseUrl",
    [
        {
            title: "fully qualified baseurl",
            baseurl: "https://example.com",
            location: undefined,
            expected: "https://example.com/"
        },
        {
            title: "fully qualified baseurl with http",
            baseurl: "http://example.com",
            location: undefined,
            expected: "http://example.com/"
        },
        {
            title: "fully qualified baseurl with custom port",
            baseurl: "https://example.com:5000",
            location: undefined,
            expected: "https://example.com:5000/"
        },
        {
            title: "website root",
            baseurl: "/",
            location: "https://example.com",
            expected: "https://example.com/"
        },
        {
            title: "website root with custom port",
            baseurl: "/",
            location: "https://example.com:5000",
            expected: "https://example.com:5000/"
        },
        {
            title: "single level prefix",
            baseurl: "/octoprint/",
            location: "https://example.com",
            expected: "https://example.com/octoprint/"
        },
        {
            title: "multi level prefix",
            baseurl: "/path/to/octoprint/",
            location: "https://example.com",
            expected: "https://example.com/path/to/octoprint/"
        },
        {
            title: "multi level prefix with http and custom port",
            baseurl: "/path/to/octoprint/",
            location: "http://example.com:5000",
            expected: "http://example.com:5000/path/to/octoprint/"
        },
        {
            title: "multi level prefix with https, custom port, no trailing slash",
            baseurl: "/path/to/octoprint",
            location: "https://example.com:5001",
            expected: "https://example.com:5001/path/to/octoprint"
        }
    ],
    (assert, params) => {
        OctoPrint.options.baseurl = params.baseurl;
        assert.equal(
            OctoPrint.getParsedBaseUrl(params.location).toString(),
            params.expected,
            "Expected: " + String(params.expected)
        );
    }
);

QUnit.test.each(
    "getCookieSuffix",
    [
        {
            title: "http with default port",
            baseurl: "http://example.com",
            expected: "_P80"
        },
        {
            title: "https with default port",
            baseurl: "https://example.com",
            expected: "_P443"
        },
        {
            title: "custom port",
            baseurl: "http://example.com:5000",
            expected: "_P5000"
        },
        {
            title: "single level prefix",
            baseurl: "https://example.com/octoprint/",
            expected: "_P443_R|octoprint"
        },
        {
            title: "multi level prefix",
            baseurl: "https://example.com/path/to/octoprint",
            expected: "_P443_R|path|to|octoprint"
        }
    ],
    (assert, params) => {
        OctoPrint.options.baseurl = params.baseurl;
        assert.equal(
            OctoPrint.getCookieSuffix(),
            params.expected,
            "Expected: " + String(params.expected)
        );
    }
);

QUnit.module("plugin API compatibility", function () {
    QUnit.test("plugin client API is available", function (assert) {
        assert.equal(
            typeof OctoPrintClient.registerPluginComponent,
            "function",
            "OctoPrintClient.registerPluginComponent is available"
        );
        assert.equal(
            typeof OctoPrintClient.registerComponent,
            "function",
            "OctoPrintClient.registerComponent is available"
        );
        assert.equal(
            typeof OctoPrintClient.prototype.getSimpleApiUrl,
            "function",
            "OctoPrintClient.getSimpleApiUrl is available"
        );
        assert.equal(
            typeof OctoPrintClient.prototype.simpleApiGet,
            "function",
            "OctoPrintClient.simpleApiGet is available"
        );
        assert.equal(
            typeof OctoPrintClient.prototype.simpleApiCommand,
            "function",
            "OctoPrintClient.simpleApiCommand is available"
        );
        assert.equal(
            typeof OctoPrintClient.prototype.getBlueprintUrl,
            "function",
            "OctoPrintClient.getBlueprintUrl is available"
        );
        assert.ok(OctoPrint.plugins, "OctoPrint.plugins registry is available");
    });

    QUnit.test("plugin components can be registered", function (assert) {
        function CompatPluginClient(base) {
            this.base = base;
        }

        OctoPrintClient.registerPluginComponent("compat_plugin", CompatPluginClient);

        const client = new OctoPrintClient({baseurl: "/"});
        assert.ok(
            client.plugins.compat_plugin instanceof CompatPluginClient,
            "registered plugin component is instantiated"
        );
        assert.strictEqual(
            client.plugins.compat_plugin.base,
            client,
            "plugin component receives the client instance"
        );
    });

    QUnit.test("plugin URLs are built as documented", function (assert) {
        assert.equal(
            OctoPrint.getSimpleApiUrl("myplugin"),
            "api/plugin/myplugin",
            "SimpleApiPlugin URL"
        );
        assert.equal(
            OctoPrint.getBlueprintUrl("myplugin"),
            "plugin/myplugin/",
            "BlueprintPlugin URL"
        );
    });
});
