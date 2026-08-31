from randomx_worker import NativeRandomXBackend, RandomXJob


class FakeRandomXAPI:
    """Deterministic RandomX API double; no native library required."""

    def __init__(self):
        self.destroyed = []
        self.released = []

    def alloc_cache(self):
        return object()

    def init_cache(self, cache, seed):
        assert len(seed) == 32

    def alloc_dataset(self):
        return object()

    def init_dataset(self, dataset, cache):
        return None

    def create_vm(self, cache, dataset):
        return object()

    def destroy_vm(self, vm):
        self.destroyed.append(vm)

    def hash(self, vm, payload):
        return b"\x00" * 32

    def release(self, cache, dataset):
        self.released.append((cache, dataset))


def make_job(job_id="same-seed-job", seed=b"\x01" * 32):
    return RandomXJob(
        blob=b"\x00" * 43,
        seed_hash=seed,
        target=(1 << 256) - 1,
        nonce_start=0,
        nonce_end=1,
        nonce_offset=39,
        job_id=job_id,
    )


def test_same_seed_replacement_clears_previous_cancel_state():
    api = FakeRandomXAPI()
    backend = NativeRandomXBackend(
        api=api,
        full_dataset=False,
    )

    job = make_job()

    backend.prepare(job)
    backend.cancel()

    results = list(
        backend.scan(
            job,
            worker_id=0,
            max_nonces=1,
        )
    )

    assert len(results) == 1
    assert results[0].job_id == "same-seed-job"
    assert results[0].meets_target is True

    backend.stop()


def test_new_seed_replacement_rebuilds_resources():
    api = FakeRandomXAPI()
    backend = NativeRandomXBackend(
        api=api,
        full_dataset=False,
    )

    first = make_job("first-job", b"\x01" * 32)
    second = make_job("second-job", b"\x02" * 32)

    first_generation = backend.prepare(first)
    second_generation = backend.prepare(second)

    assert second_generation > first_generation
    assert backend.generation == second_generation

    backend.stop()
