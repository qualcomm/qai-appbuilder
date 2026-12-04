if (NOT DEFINED LLAMACPP_SRC_DIR)
    message(FATAL_ERROR "LLAMACPP_SRC_DIR must be defined")
endif()

set(F1 "${LLAMACPP_SRC_DIR}/ggml/src/ggml-opencl/ggml-opencl.cpp")
set(F2 "${LLAMACPP_SRC_DIR}/ggml/src/ggml-opencl/kernels/softmax_4_f16.cl")

if (NOT EXISTS "${F1}" OR NOT EXISTS "${F2}")
    message(FATAL_ERROR "llama.cpp opencl source files not found under ${LLAMACPP_SRC_DIR}")
endif()

file(READ "${F1}" C1)
file(READ "${F2}" C2)

set(OLD1 "n_q_chunk >= n_q && (int64_t)n_q*(n_head/n_head_kv) <= 32 &&")
set(NEW1 "n_q_chunk >= n_q && (int64_t)n_q*(n_head/n_head_kv) <= 48 &&")
set(OLD2 "#define FA_KQVD_MAXC 32")
set(NEW2 "#define FA_KQVD_MAXC 48")

string(FIND "${C1}" "${NEW1}" FOUND_NEW1)
string(FIND "${C2}" "${NEW2}" FOUND_NEW2)

if (NOT FOUND_NEW1 EQUAL -1 AND NOT FOUND_NEW2 EQUAL -1)
    message(STATUS "Libllama.cpp already patched with FA_KQVD_MAXC=48, skipping")
    return()
endif()

string(FIND "${C1}" "${OLD1}" FOUND_OLD1)
string(FIND "${C2}" "${OLD2}" FOUND_OLD2)

if (FOUND_OLD1 EQUAL -1 OR FOUND_OLD2 EQUAL -1)
    message(FATAL_ERROR "Failed to locate exact patch anchor for FA_KQVD_MAXC=48 in llama.cpp OpenCL sources (submodule pin may have changed)")
endif()

string(REPLACE "${OLD1}" "${NEW1}" C1 "${C1}")
string(REPLACE "${OLD2}" "${NEW2}" C2 "${C2}")

file(WRITE "${F1}" "${C1}")
file(WRITE "${F2}" "${C2}")

message(STATUS "Successfully patched Libllama.cpp with FA_KQVD_MAXC=48 (ggml-opencl.cpp + softmax_4_f16.cl)")
