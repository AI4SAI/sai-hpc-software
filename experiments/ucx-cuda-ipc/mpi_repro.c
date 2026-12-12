/* Run two local ranks, each with one different GPU visible to CUDA. */
#include <cuda_runtime_api.h>
#include <mpi.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { SMALL = 32768, LARGE = 2 * SMALL, ROUNDS = 30 };
static int rank = -1;

static void fail(const char *reason)
{
    fprintf(stderr, "rank %d: %s\n", rank, reason);
    MPI_Abort(MPI_COMM_WORLD, EXIT_FAILURE);
    exit(EXIT_FAILURE);
}

#define MPI_CHECK(call) do { if ((call) != MPI_SUCCESS) fail(#call); } while (0)
#define CUDA_CHECK(call) do {                                              \
    cudaError_t err = (call);                                              \
    if (err != cudaSuccess) {                                              \
        fprintf(stderr, "%s: %s\n", #call, cudaGetErrorString(err));        \
        fail("CUDA operation failed");                                     \
    }                                                                      \
} while (0)

static void check_placement(void)
{
    int size, count;
    MPI_Comm local;
    char pci[32] = {0}, peer[32];

    MPI_CHECK(MPI_Comm_size(MPI_COMM_WORLD, &size));
    if (size != 2)
        fail("expected exactly two ranks");
    MPI_CHECK(MPI_Comm_split_type(MPI_COMM_WORLD, MPI_COMM_TYPE_SHARED, rank,
                                  MPI_INFO_NULL, &local));
    MPI_CHECK(MPI_Comm_size(local, &size));
    MPI_CHECK(MPI_Comm_free(&local));
    if (size != 2)
        fail("both ranks must share a node");

    CUDA_CHECK(cudaGetDeviceCount(&count));
    if (count != 1)
        fail("bind one visible GPU per rank before launch");
    CUDA_CHECK(cudaSetDevice(0));
    CUDA_CHECK(cudaDeviceGetPCIBusId(pci, sizeof pci, 0));
    MPI_CHECK(MPI_Sendrecv(pci, sizeof pci, MPI_CHAR, 1 - rank, 0,
                           peer, sizeof peer, MPI_CHAR, 1 - rank, 0,
                           MPI_COMM_WORLD, MPI_STATUS_IGNORE));
    if (!strcmp(pci, peer))
        fail("both ranks selected the same PCI device");
}

static int lower_overlap(uintptr_t old, uintptr_t replacement)
{
    return replacement < old && old - replacement < LARGE;
}

static unsigned char pattern(int offset, int sequence)
{
    return (unsigned char)(offset + 31 * (offset >> 8) + 67 * sequence);
}

static void transfer(void *buffer, int bytes, int sequence)
{
    static unsigned char host[LARGE];
    if (rank == 0) {
        for (int i = 0; i < bytes; ++i)
            host[i] = pattern(i, sequence);
        CUDA_CHECK(cudaMemcpy(buffer, host, bytes, cudaMemcpyHostToDevice));
        CUDA_CHECK(cudaDeviceSynchronize());
        MPI_CHECK(MPI_Send(buffer, bytes, MPI_BYTE, 1, sequence, MPI_COMM_WORLD));
    } else {
        MPI_Status status;
        int received;
        MPI_CHECK(MPI_Recv(buffer, bytes, MPI_BYTE, 0, sequence, MPI_COMM_WORLD, &status));
        MPI_CHECK(MPI_Get_count(&status, MPI_BYTE, &received));
        if (received != bytes)
            fail("unexpected message length");
        CUDA_CHECK(cudaMemcpy(host, buffer, bytes, cudaMemcpyDeviceToHost));
        for (int i = 0; i < bytes; ++i) {
            if (host[i] != pattern(i, sequence)) {
                fprintf(stderr, "message %d byte %d: got %u, expected %u\n",
                        sequence, i, (unsigned)host[i], (unsigned)pattern(i, sequence));
                fail("payload mismatch");
            }
        }
    }
    /* The sender may recycle the allocation only after the peer checked it. */
    MPI_CHECK(MPI_Barrier(MPI_COMM_WORLD));
}

int main(int argc, char **argv)
{
    int overlaps = 0;
    void *recv;

    if (MPI_Init(&argc, &argv) != MPI_SUCCESS)
        return EXIT_FAILURE;
    MPI_CHECK(MPI_Comm_set_errhandler(MPI_COMM_WORLD, MPI_ERRORS_RETURN));
    MPI_CHECK(MPI_Comm_rank(MPI_COMM_WORLD, &rank));
    check_placement();
    /* Keep the initial allocation on both ranks to preserve allocator layout. */
    CUDA_CHECK(cudaMalloc(&recv, LARGE));
    for (int round = 0; round < ROUNDS; ++round) {
        void *lower = NULL, *old = NULL, *upper = NULL, *replacement = NULL;
        if (rank == 0) {
            CUDA_CHECK(cudaMalloc(&lower, SMALL));
            CUDA_CHECK(cudaMalloc(&old, SMALL));
            CUDA_CHECK(cudaMalloc(&upper, SMALL));
        }
        transfer(rank == 0 ? old : recv, SMALL, 2 * round + 1);
        if (rank == 0) {
            uintptr_t address = (uintptr_t)old;
            CUDA_CHECK(cudaFree(old));
            CUDA_CHECK(cudaFree(lower));
            CUDA_CHECK(cudaMalloc(&replacement, LARGE));
            overlaps += lower_overlap(address, (uintptr_t)replacement);
        }
        transfer(rank == 0 ? replacement : recv, LARGE, 2 * round + 2);
        if (rank == 0) {
            CUDA_CHECK(cudaFree(replacement));
            CUDA_CHECK(cudaFree(upper));
        }
    }
    CUDA_CHECK(cudaFree(recv));
    MPI_CHECK(MPI_Bcast(&overlaps, 1, MPI_INT, 0, MPI_COMM_WORLD));
    if (MPI_Finalize() != MPI_SUCCESS)
        return EXIT_FAILURE;
    if (rank == 0)
        printf("%s exact data checks completed, lower_overlap_count=%d rounds=%d\n",
               overlaps ? "PASS" : "INCONCLUSIVE", overlaps, ROUNDS);
    return overlaps ? EXIT_SUCCESS : 77;
}
