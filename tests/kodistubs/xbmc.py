LOGERROR = 4
LOGDEBUG = 0
LOGINFO = 1
builtins = []


class Monitor:
    def __init__(self):
        self.aborted = False
        self.waits = []

    def abortRequested(self):
        return self.aborted

    def waitForAbort(self, seconds):
        self.waits.append(seconds)
        return self.aborted


def executebuiltin(command):
    builtins.append(command)


def executeJSONRPC(request):
    raise AssertionError("JSON-RPC response must be configured by the test")

logs = []
conditions = {}


def log(message, level):
    logs.append((message, level))


def getCondVisibility(condition):
    return conditions.get(condition, False)
