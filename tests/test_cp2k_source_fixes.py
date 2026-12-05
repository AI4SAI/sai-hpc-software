"""Guard source repair against duplicate insertion and unrelated source edits."""
import hashlib
import gzip
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'controller'))
import cp2k_source_fixes as fixes


class ELPASetupFixTests(unittest.TestCase):
    def test_repair_is_idempotent_and_records_exact_source_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source/src/fm/cp_fm_elpa.F'
            source.parent.mkdir(parents=True)
            original = 'SUBROUTINE test\n' + fixes.DECLARATION + fixes.ANCHOR + 'END SUBROUTINE\n'
            source.write_text(original)
            record = fixes.fix(root / 'source', root / 'metadata')
            self.assertTrue(record['applied'])
            self.assertEqual(record['before_sha256'], hashlib.sha256(original.encode()).hexdigest())
            changed = source.read_bytes()
            self.assertEqual(changed.count(b'elpa_obj%setup_gpu()'), 1)
            again = fixes.fix(root / 'source', root / 'metadata')
            self.assertFalse(again['applied'])
            self.assertEqual(source.read_bytes(), changed)

    def test_unknown_source_is_preserved_and_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source/src/fm/cp_fm_elpa.F'
            source.parent.mkdir(parents=True)
            source.write_text('unexpected changed source\n')
            with self.assertRaisesRegex(ValueError, 'unrecognized'):
                fixes.fix(root / 'source', root / 'metadata')
            self.assertEqual(source.read_text(), 'unexpected changed source\n')
            self.assertFalse((root / 'metadata').exists())


class NCCLProgressFixTests(unittest.TestCase):
    def test_unrelated_edits_and_upstream_barrier(self):
        fixture = Path(__file__).parent / 'fixtures/cp2k_cusolver_0fa5e2d5.c.gz'
        original = gzip.decompress(fixture.read_bytes()) + b'\n/* unrelated change */\n'
        broadcast = fixes.NCCL_BROADCAST.replace('comm);', 'ctx->comm);').encode()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'src/fm/cp_fm_cusolver.c'
            source.parent.mkdir(parents=True)
            source.write_bytes(original)
            self.assertTrue(fixes.fix_nccl_progress(root, root / 'metadata')['applied'])
            upstream = original.replace(broadcast, broadcast + b'  MPI_Barrier(ctx->comm);\n')
            source.write_bytes(upstream)
            self.assertFalse(fixes.fix_nccl_progress(root, root / 'metadata')['applied'])
            self.assertEqual(source.read_bytes(), upstream)

    def test_reviewed_daily_sources_only_change_context_bootstrap_and_are_idempotent(self):
        layouts = (
            ('be0de0a7', '8953ed28c2dc261c00e55e8d5a51ff9dc26050de28934ae54fc7f102a1386c23',
             '8dd2ad5635cdbc4069b499c2fdc69e71eb7e8a012441345104bdedb2deccfaaf'),
            ('0fa5e2d5', 'a183434c133d66ac29632e24463af26cbbb40961d008c6480311a36c95a73980',
             'c4825a9a3e81b68b821d141efbf9b61740e94e1136ed019ef3bd61dbd4721996'),
            ('8c076d70', 'd3aeb3a30b627d5a3af0d8e3afe5956f69dd944a6c84f8daa01448e67e361aed',
             'd649017c7a99fb34c66e45ddfe78f1370102884bed90c4e4e0d5684959d4809a'),
        )
        for revision, before_sha, after_sha in layouts:
            with self.subTest(revision=revision), tempfile.TemporaryDirectory() as folder:
                original = gzip.decompress((Path(__file__).parent / 'fixtures' /
                                            f'cp2k_cusolver_{revision}.c.gz').read_bytes())
                self.assertEqual(hashlib.sha256(original).hexdigest(), before_sha)
                root = Path(folder)
                source = root / 'source/src/fm/cp_fm_cusolver.c'
                source.parent.mkdir(parents=True)
                source.write_bytes(original)
                record = fixes.fix_nccl_progress(root / 'source', root / 'metadata')
                repaired = source.read_bytes()
                self.assertTrue(record['applied'])
                self.assertEqual(record['bootstrap_sites'], 1)
                self.assertEqual(record['after_sha256'], after_sha)
                progress = fixes.NCCL_PROGRESS.replace('comm);', 'ctx->comm);').encode()
                self.assertEqual(repaired.count(progress), 1)
                # Removing exactly the new barrier must recover every original
                # byte, including #6701's complex generalized upload changes.
                self.assertEqual(repaired.replace(progress, b''), original)
                self.assertIn(b'MPI_Bcast(&nccl_id, sizeof(nccl_id), MPI_BYTE, 0, ctx->comm);\n'
                              + progress + b'  NCCL_CHECK(ncclCommInitRank(', repaired)
                self.assertLess(repaired.index(b'    return ctx;'), repaired.index(progress))
                self.assertFalse(fixes.fix_nccl_progress(root / 'source', root / 'metadata')['applied'])
                self.assertEqual(source.read_bytes(), repaired)

    def test_call_spacing_is_preserved_but_extra_calls_are_rejected(self):
        fixture = Path(__file__).parent / 'fixtures/cp2k_cusolver_8c076d70.c.gz'
        original = gzip.decompress(fixture.read_bytes())
        call = b'NCCL_CHECK(ncclCommInitRank(&ctx->nccl_comm, nranks, nccl_id, rank));'
        spaced = call.replace(b'CHECK(', b'CHECK( \n    ').replace(b'Rank(', b'Rank (')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'src/fm/cp_fm_cusolver.c'
            source.parent.mkdir(parents=True)
            metadata = root / 'metadata'
            for extra in (call, spaced, b'ncclCommInitRank (&other, nranks, nccl_id, rank);'):
                with self.subTest(extra=extra):
                    changed = original.replace(call, call + b'\n  ' + extra)
                    source.write_bytes(changed)
                    with self.assertRaises(ValueError):
                        fixes.fix_nccl_progress(root, metadata)
                    self.assertEqual(source.read_bytes(), changed)
                    self.assertFalse(metadata.exists())
            changed = original.replace(call, spaced)
            source.write_bytes(changed)
            self.assertTrue(fixes.fix_nccl_progress(root, metadata)['applied'])
            repaired = source.read_bytes()
            progress = fixes.NCCL_PROGRESS.replace('comm);', 'ctx->comm);').encode()
            self.assertEqual(repaired.replace(progress, b'', 1), changed)
            self.assertFalse(fixes.fix_nccl_progress(root, metadata)['applied'])
            self.assertEqual(source.read_bytes(), repaired)

    def test_daily_sources_reject_changed_communicator_or_barrier_at_wrong_location(self):
        for revision in ('be0de0a7', '0fa5e2d5'):
            original = gzip.decompress((Path(__file__).parent / 'fixtures' /
                                        f'cp2k_cusolver_{revision}.c.gz').read_bytes())
            changes = (
                original.replace(b'#if defined(__CUSOLVERMP_NCCL)\n  ncclUniqueId',
                                 b'#if defined(OTHER_BACKEND)\n  ncclUniqueId'),
                original.replace(b'MPI_Comm_rank(ctx->comm,', b'MPI_Comm_rank(comm,'),
                original.replace(b'&ctx->nccl_comm, nranks', b'&other_comm, nranks'),
                original.replace(b'MPI_Comm_dup(comm, &ctx->comm);', b'ctx->comm = comm;'),
                original.replace(b'    return ctx;', b'    MPI_Barrier(ctx->comm);\n    return ctx;'),
                original.replace(b'  ncclUniqueId nccl_id;',
                                 b'  MPI_Barrier(ctx->comm);\n  ncclUniqueId nccl_id;'),
            )
            for changed in changes:
                with self.subTest(revision=revision), tempfile.TemporaryDirectory() as folder:
                    self.assertNotEqual(changed, original)
                    root = Path(folder)
                    source = root / 'source/src/fm/cp_fm_cusolver.c'
                    source.parent.mkdir(parents=True)
                    source.write_bytes(changed)
                    with self.assertRaisesRegex(ValueError, hashlib.sha256(changed).hexdigest()):
                        fixes.fix_nccl_progress(root / 'source', root / 'metadata')
                    self.assertEqual(source.read_bytes(), changed)
                    self.assertFalse((root / 'metadata').exists())

    def test_real_release_source_repair_and_repeated_application(self):
        fixture = Path(__file__).parent / 'fixtures/cp2k_cusolver_v2026_2.c.gz'
        original = gzip.decompress(fixture.read_bytes())
        self.assertEqual(hashlib.sha256(original).hexdigest(),
                         '379cda72ac8c18e18f30ffd019b37ae0e8216572c40f5e6ad2fbceb6decd4ad8')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source/src/fm/cp_fm_cusolver.c'
            source.parent.mkdir(parents=True)
            source.write_bytes(original)
            record = fixes.fix_nccl_progress(root / 'source', root / 'metadata')
            self.assertTrue(record['applied'])
            repaired = source.read_bytes()
            self.assertEqual(hashlib.sha256(repaired).hexdigest(),
                             'eb22082437dbee127fedd77a8f7e2f7cb05444b507b2a4be29843cc1fa9ceff3')
            self.assertEqual(repaired.count(b'MPI_Barrier(comm);'), 6)
            self.assertEqual(json.loads((root / 'metadata/nccl-mpi-progress-fix.json').read_text()), record)
            self.assertFalse(fixes.fix_nccl_progress(root / 'source', root / 'metadata')['applied'])
            self.assertEqual(source.read_bytes(), repaired)

    def test_shared_context_source_repairs_only_initialization_and_is_idempotent(self):
        fixture = Path(__file__).parent / 'fixtures/cp2k_cusolver_0761fd1b.c.gz'
        original = gzip.decompress(fixture.read_bytes())
        self.assertEqual(hashlib.sha256(original).hexdigest(),
                         '9f68fe666f1f1c9da411c8bd6dd7810dd8572c39c486efbe4afb4a3c15e14b31')
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source/src/fm/cp_fm_cusolver.c'
            source.parent.mkdir(parents=True)
            source.write_bytes(original)
            record = fixes.fix_nccl_progress(root / 'source', root / 'metadata')
            self.assertTrue(record['applied'])
            self.assertEqual(record['bootstrap_sites'], 1)
            repaired = source.read_bytes()
            self.assertEqual(hashlib.sha256(repaired).hexdigest(),
                             '6fa681c45d5dce92eeb33a7047a851d5bcc5146133e4e50d48804a30f1fa7b40')
            self.assertEqual(repaired.count(b'MPI_Barrier(ctx->comm);'), 1)
            self.assertIn(b'MPI_Barrier(ctx->comm);\n'
                          b'  NCCL_CHECK(ncclCommInitRank(&ctx->nccl_comm, nranks, nccl_id, rank));',
                          repaired)
            self.assertLess(repaired.index(b'    return ctx;'),
                            repaired.index(b'MPI_Barrier(ctx->comm);'))
            self.assertEqual(json.loads((root / 'metadata/nccl-mpi-progress-fix.json').read_text()), record)
            self.assertFalse(fixes.fix_nccl_progress(root / 'source', root / 'metadata')['applied'])
            self.assertEqual(source.read_bytes(), repaired)

    def test_changed_shared_context_source_is_not_silently_patched(self):
        fixture = Path(__file__).parent / 'fixtures/cp2k_cusolver_0761fd1b.c.gz'
        original = gzip.decompress(fixture.read_bytes())
        changed = original.replace(b'  MPI_Comm_dup(comm, &ctx->comm);',
                                   b'  ctx->comm = comm;')
        self.assertNotEqual(changed, original)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source/src/fm/cp_fm_cusolver.c'
            source.parent.mkdir(parents=True)
            source.write_bytes(changed)
            with self.assertRaisesRegex(ValueError, hashlib.sha256(changed).hexdigest()):
                fixes.fix_nccl_progress(root / 'source', root / 'metadata')
            self.assertEqual(source.read_bytes(), changed)
            self.assertFalse((root / 'metadata').exists())

    def test_changed_upstream_source_is_preserved_and_requires_review(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'source/src/fm/cp_fm_cusolver.c'
            source.parent.mkdir(parents=True)
            source.write_bytes(b'changed upstream cuSOLVER implementation\n')
            with self.assertRaisesRegex(ValueError, 'unrecognized'):
                fixes.fix_nccl_progress(root / 'source', root / 'metadata')
            self.assertEqual(source.read_bytes(), b'changed upstream cuSOLVER implementation\n')
            self.assertFalse((root / 'metadata').exists())
