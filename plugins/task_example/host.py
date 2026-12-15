import asyncio


class Host:
    def __init__(self, application):
        self.tasks = application.services.tasks.producer('task:task_example:count')
        self.worker = None

    async def start(self):
        self.worker = asyncio.create_task(self.run())

    async def run(self):
        while True:
            for task in self.tasks.list():
                if task['state'] == 'active':
                    self.tasks.report(task['id'], expected_version=task['version'], state='completed',
                                      result={'characters': len(task['payload']['data']['text'])})
            await asyncio.sleep(.5)

    async def stop(self):
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
            self.worker = None


def create_host(application):
    return Host(application)
