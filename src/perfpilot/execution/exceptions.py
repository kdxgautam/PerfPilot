"""Infrastructure and policy errors; nonzero command exits are normal results."""


class ExecutionError(Exception):
    """Base error with public, credential-free context."""


class DockerUnavailable(ExecutionError):
    pass


class ImagePreparationError(ExecutionError):
    pass


class ContainerLifecycleError(ExecutionError):
    pass


class InvalidEnvironmentState(ExecutionError):
    pass


class UnsafeCommand(ExecutionError):
    pass


class UnsafeRepositoryPath(ExecutionError):
    pass


class PatchValidationError(ExecutionError):
    pass


class InfrastructureExecutionError(ExecutionError):
    pass
