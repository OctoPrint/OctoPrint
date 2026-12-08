from . import CheckResult, HealthCheck, Result


class EventHandlersShellCheck(HealthCheck):
    key = "event_handlers_shell"

    def perform_check(self, force: bool = False) -> CheckResult:
        from octoprint.settings import settings as s

        settings = s()

        events = settings.get(["events"])
        if events:
            subs = [
                sub
                for sub in events.get("subscriptions", [])
                if sub.get("type") == "system"
            ]

            implicit_shell = len([sub for sub in subs if sub.get("shell") is None])
            explicit_shell = len([sub for sub in subs if sub.get("shell") is True])

            context = {"implicit": implicit_shell, "explicit": explicit_shell}

            if implicit_shell:
                return CheckResult(result=Result.ISSUE, context=context)
            elif explicit_shell:
                return CheckResult(result=Result.INFO, context=context)

        return CheckResult(result=Result.OK)
