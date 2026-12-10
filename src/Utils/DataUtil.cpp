//==============================================================================
//
// Copyright (c) 2023, Qualcomm Innovation Center, Inc. All rights reserved.
// 
// SPDX-License-Identifier: BSD-3-Clause
//
//==============================================================================

#ifdef _WIN32
#pragma warning(push)
#pragma warning(disable:4267)
#endif

#include <cmath>
#include <fstream>
#include <iostream>
#include <numeric>
#include <queue>
#if !defined(__ANDROID__) && !defined(__linux__)
#include <execution>
#endif
#include <algorithm>
#include <bit>
#include <cmath>
#include <cstddef>
#include <cstdint>

#if defined(__aarch64__) || defined(_M_ARM64) || defined(__ANDROID__)
  #include <arm_neon.h>
#endif
#ifdef _WIN32
#include <intrin.h>
#endif
#include "DataUtil.hpp"
#include "Logger.hpp"
#include "PAL/Directory.hpp"
#include "PAL/FileOp.hpp"
#include "PAL/Path.hpp"

#define PARALLEL 1  // wd. Improve performance through std::transform and NEON.

using namespace qnn;
using namespace qnn::tools;

std::tuple<datautil::StatusCode, size_t> datautil::getDataTypeSizeInBytes(Qnn_DataType_t dataType) {
  if (g_dataTypeToSize.find(dataType) == g_dataTypeToSize.end()) {
    QNN_ERROR("Invalid qnn data type provided");
    return std::make_tuple(StatusCode::INVALID_DATA_TYPE, 0);
  }
  return std::make_tuple(StatusCode::SUCCESS, g_dataTypeToSize.find(dataType)->second);
}

size_t datautil::calculateElementCount(std::vector<size_t> dims) {
  if (dims.size() == 0) {
    return 0;
  }
  return std::accumulate(dims.begin(), dims.end(), 1, std::multiplies<size_t>());
}

std::tuple<datautil::StatusCode, size_t> datautil::calculateLength(std::vector<size_t> dims,
                                                                   Qnn_DataType_t dataType) {
  if (dims.size() == 0) {
    QNN_ERROR("dims.size() is zero");
    return std::make_tuple(StatusCode::INVALID_DIMENSIONS, 0);
  }
  StatusCode returnStatus{StatusCode::SUCCESS};
  size_t length{0};
  std::tie(returnStatus, length) = getDataTypeSizeInBytes(dataType);
  if (StatusCode::SUCCESS != returnStatus) {
    return std::make_tuple(returnStatus, 0);
  }
  length *= calculateElementCount(dims);
  return std::make_tuple(StatusCode::SUCCESS, length);
}

datautil::StatusCode datautil::readDataFromFile(std::string filePath,
                                                std::vector<size_t> dims,
                                                Qnn_DataType_t dataType,
                                                uint8_t* buffer) {
  if (nullptr == buffer) {
    QNN_ERROR("buffer is nullptr");
    return StatusCode::INVALID_BUFFER;
  }
  std::ifstream in(filePath, std::ifstream::binary);
  if (!in) {
    QNN_ERROR("Failed to open input file: %s", filePath.c_str());
    return StatusCode::FILE_OPEN_FAIL;
  }
  in.seekg(0, in.end);
  const size_t length = in.tellg();
  in.seekg(0, in.beg);
  StatusCode err{StatusCode::SUCCESS};
  size_t l{0};
  std::tie(err, l) = datautil::calculateLength(dims, dataType);
  if (StatusCode::SUCCESS != err) {
    return err;
  }
  if (length != l) {
    QNN_ERROR("Input file %s: file size in bytes (%d), should be equal to: %d",
              filePath.c_str(),
              length,
              l);
    return StatusCode::DATA_SIZE_MISMATCH;
  }

  if (!in.read(reinterpret_cast<char*>(buffer), length)) {
    QNN_ERROR("Failed to read the contents of: %s", filePath.c_str());
    return StatusCode::DATA_READ_FAIL;
  }
  return StatusCode::SUCCESS;
}

datautil::ReadBatchDataRetType_t datautil::readBatchData(const std::vector<std::string>& filePaths,
                                                         const size_t filePathsIndexOffset,
                                                         const bool loopBackToStart,
                                                         const std::vector<size_t>& dims,
                                                         const Qnn_DataType_t dataType,
                                                         uint8_t* buffer) {
  if (nullptr == buffer) {
    QNN_ERROR("buffer is nullptr");
    return std::make_tuple(StatusCode::INVALID_BUFFER, 0, 0);
  }
  StatusCode err{StatusCode::SUCCESS};
  size_t tensorLength{0};
  std::tie(err, tensorLength) = datautil::calculateLength(dims, dataType);
  if (StatusCode::SUCCESS != err) {
    return std::make_tuple(err, 0, 0);
  }
  size_t numInputsCopied = 0;
  size_t numBatchSize    = 0;
  size_t totalLength     = 0;
  size_t fileIndex       = filePathsIndexOffset;
  while (true) {
    if (fileIndex >= filePaths.size()) {
      if (loopBackToStart && !filePaths.empty()) {
        fileIndex = fileIndex % filePaths.size();
      } else {
        if (numBatchSize == 0) {
          numBatchSize = 1;
        } else {
          const size_t safe_batch_size = numBatchSize;
          numBatchSize += (tensorLength - totalLength) / (totalLength / safe_batch_size);
        }
        // pad the vector with zeros
        memset(buffer + totalLength, 0, (tensorLength - totalLength) * sizeof(char));
        break;
      }
    }
    std::ifstream in(filePaths[fileIndex], std::ifstream::binary);
    if (!in) {
      QNN_ERROR("Failed to open input file: %s", (filePaths[fileIndex]).c_str());
      return std::make_tuple(StatusCode::FILE_OPEN_FAIL, numInputsCopied, numBatchSize);
    }
    in.seekg(0, in.end);
    const size_t fileSize = in.tellg();
    in.seekg(0, in.beg);
    if ((tensorLength % fileSize) != 0 || fileSize > tensorLength || fileSize == 0) {
      QNN_ERROR(
          "Given input file %s with file size in bytes %d. If the model expects a batch size of "
          "one, the file size should match the tensor extent: %d bytes. If the model expects a "
          "batch size > 1, the file size should evenly divide the tensor extent: %d bytes.",
          filePaths[fileIndex].c_str(),
          fileSize,
          tensorLength,
          tensorLength);
      return std::make_tuple(StatusCode::DATA_SIZE_MISMATCH, numInputsCopied, numBatchSize);
    }
    if (!in.read(reinterpret_cast<char*>(buffer + (numInputsCopied * fileSize)), fileSize)) {
      QNN_ERROR("Failed to read the contents of: %s", filePaths.front().c_str());
      return std::make_tuple(StatusCode::DATA_READ_FAIL, numInputsCopied, numBatchSize);
    }
    totalLength += fileSize;
    numInputsCopied += 1;
    numBatchSize += 1;
    fileIndex += 1;
    if (totalLength >= tensorLength) {
      break;
    }
  }
  return std::make_tuple(StatusCode::SUCCESS, numInputsCopied, numBatchSize);
}

std::tuple<datautil::StatusCode, size_t> datautil::getFileSize(std::string filePath) {
  std::ifstream in(filePath, std::ifstream::binary);
  if (!in) {
    QNN_ERROR("Failed to open input file: %s", filePath.c_str());
    return std::make_tuple(StatusCode::FILE_OPEN_FAIL, 0);
  }
  in.seekg(0, in.end);
  const size_t length = in.tellg();
  in.seekg(0, in.beg);
  return std::make_tuple(StatusCode::SUCCESS, length);
}

datautil::StatusCode datautil::readBinaryFromFile(std::string filePath,
                                                  uint8_t* buffer,
                                                  size_t bufferSize) {
  if (nullptr == buffer) {
    QNN_ERROR("buffer is nullptr");
    return StatusCode::INVALID_BUFFER;
  }
  std::ifstream in(filePath, std::ifstream::binary);
  if (!in) {
    QNN_ERROR("Failed to open input file: %s", filePath.c_str());
    return StatusCode::FILE_OPEN_FAIL;
  }
  if (!in.read(reinterpret_cast<char*>(buffer), bufferSize)) {
    QNN_ERROR("Failed to read the contents of: %s", filePath.c_str());
    return StatusCode::DATA_READ_FAIL;
  }
  return StatusCode::SUCCESS;
}

#ifndef __hexagon__
datautil::StatusCode datautil::writeDataToFile(std::string fileDir,
                                               std::string fileName,
                                               std::vector<size_t> dims,
                                               Qnn_DataType_t dataType,
                                               uint8_t* buffer) {
  if (nullptr == buffer) {
    QNN_ERROR("buffer is nullptr");
    return StatusCode::INVALID_BUFFER;
  }
  if (!pal::Directory::makePath(fileDir)) {
    QNN_ERROR("Failed to create output directory: %s", fileDir.c_str());
    return StatusCode::DIRECTORY_CREATE_FAIL;
  }
  const std::string outputPath(fileDir + pal::Path::getSeparator() + fileName);
  std::ofstream os(outputPath, std::ofstream::binary);
  if (!os) {
    QNN_ERROR("Failed to open output file for writing: %s", outputPath.c_str());
    return StatusCode::FILE_OPEN_FAIL;
  }
  StatusCode err{StatusCode::SUCCESS};
  size_t length{0};
  std::tie(err, length) = datautil::calculateLength(dims, dataType);
  if (StatusCode::SUCCESS != err) {
    return err;
  }
  for (size_t l = 0; l < length; l++) {
    os.write(reinterpret_cast<char*>(&(*(buffer + l))), 1);
  }
  return StatusCode::SUCCESS;
}

datautil::StatusCode datautil::writeBatchDataToFile(std::vector<std::string> fileDirs,
                                                    std::string fileName,
                                                    std::vector<size_t> dims,
                                                    Qnn_DataType_t dataType,
                                                    uint8_t* buffer,
                                                    const size_t batchSize) {
  if (nullptr == buffer) {
    QNN_ERROR("buffer is nullptr");
    return StatusCode::INVALID_BUFFER;
  }
  StatusCode err{StatusCode::SUCCESS};
  size_t length{0};
  std::tie(err, length) = datautil::calculateLength(dims, dataType);
  if (StatusCode::SUCCESS != err) {
    return err;
  }
  auto outputSize = (length / batchSize);
  for (size_t batchIndex = 0; batchIndex < fileDirs.size(); batchIndex++) {
    std::string fileDir = fileDirs[batchIndex];
    if (!pal::Directory::makePath(fileDir)) {
      QNN_ERROR("Failed to create output directory: %s", fileDir.c_str());
      return StatusCode::DIRECTORY_CREATE_FAIL;
    }
    const std::string outputPath(fileDir + pal::Path::getSeparator() + fileName);
    std::ofstream os(outputPath, std::ofstream::binary);
    if (!os) {
      QNN_ERROR("Failed to open output file for writing: %s", outputPath.c_str());
      return StatusCode::FILE_OPEN_FAIL;
    }
    for (size_t l = 0; l < outputSize; l++) {
      size_t bufferIndex = l + (batchIndex * outputSize);
      os.write(reinterpret_cast<char*>(&(*(buffer + bufferIndex))), 1);
    }
  }
  return StatusCode::SUCCESS;
}

datautil::StatusCode datautil::writeBinaryToFile(std::string fileDir,
                                                 std::string fileName,
                                                 uint8_t* buffer,
                                                 size_t bufferSize) {
  if (nullptr == buffer) {
    QNN_ERROR("buffer is nullptr");
    return StatusCode::INVALID_BUFFER;
  }
  if (!pal::Directory::makePath(fileDir)) {
    QNN_ERROR("Failed to create output directory: %s", fileDir.c_str());
    return StatusCode::DIRECTORY_CREATE_FAIL;
  }
  const std::string outputPath(fileDir + pal::Path::getSeparator() + fileName);
  std::ofstream os(outputPath, std::ofstream::binary);
  if (!os) {
    QNN_ERROR("Failed to open output file for writing: %s", outputPath.c_str());
    return StatusCode::FILE_OPEN_FAIL;
  }
  os.write(reinterpret_cast<char*>(buffer), bufferSize);
  return StatusCode::SUCCESS;
}
#endif

// Enabling fp16 execution
static inline float datautil::fp16_ieee_to_fp32_value(uint16_t h) {
    const uint32_t w = (uint32_t) h << 16;
    const uint32_t sign = w & UINT32_C(0x80000000);
    const uint32_t two_w = w + w;
    const uint32_t exp_offset = UINT32_C(0xE0) << 23;
#if defined(__STDC_VERSION__) && (__STDC_VERSION__ >= 199901L) || defined(__GNUC__) && !defined(__STRICT_ANSI__)
    const float exp_scale = 0x1.0p-112f;
#else
    const float exp_scale = fp32_from_bits(UINT32_C(0x7800000));
#endif
    const float normalized_value = fp32_from_bits((two_w >> 4) + exp_offset) * exp_scale;
    const uint32_t magic_mask = UINT32_C(126) << 23;
    const float magic_bias = 0.5f;
    const float denormalized_value = fp32_from_bits((two_w >> 17) | magic_mask) - magic_bias;
    const uint32_t denormalized_cutoff = UINT32_C(1) << 27;
    const uint32_t result = sign |
        (two_w < denormalized_cutoff ? fp32_to_bits(denormalized_value) : fp32_to_bits(normalized_value));
    return fp32_from_bits(result);
}

// Enabling fp16 execution
/*
 * Convert a 32-bit floating-point number in IEEE single-precision format to a 16-bit floating-point number in
 * IEEE half-precision format, in bit representation.
 *
 * @note The implementation relies on IEEE-like (no assumption about rounding mode and no operations on denormals)
 * floating-point operations and bitcasts between integer and floating-point variables.
 */
bool datautil::floatNToFloat32(float* out,
                     uint8_t* in,
                     size_t numElements,
                     uint8_t bitWidth)
{
    if(numElements == 0) {
        return false;
    }

    if(bitWidth == 16){
#ifndef __hexagon__
        uint16_t *temp = (uint16_t *)in;
        size_t i = 0;
#if defined(__aarch64__) || defined(_M_ARM64)
        // NEON fast path: FCVTL (vcvt_f32_f16) is part of baseline AArch64 (no FP16 arithmetic
        // extension needed) and is bit-exact with the scalar fp16_ieee_to_fp32_value() below,
        // including denormals, +-inf and NaN. 8 elements per iteration, unaligned-safe loads.
        for (; i + 8 <= numElements; i += 8) {
            const uint16x8_t u16 = vld1q_u16(temp + i);
            const float32x4_t lo = vcvt_f32_f16(vreinterpret_f16_u16(vget_low_u16(u16)));
            const float32x4_t hi = vcvt_f32_f16(vreinterpret_f16_u16(vget_high_u16(u16)));
            vst1q_f32(out + i, lo);
            vst1q_f32(out + i + 4, hi);
        }
#endif
        for(; i < numElements; i++){
            out[i] = fp16_ieee_to_fp32_value(temp[i]);
        }
#else
        return false;
#endif //__hexagon__
    }
    else if(bitWidth == 32) {
        float* inFloat = reinterpret_cast<float*>(in);
        for (size_t i = 0; i < numElements; i++) {
            out[i] = inFloat[i];
        }
    }
    else {
        return false;
    }

    return true;
}

// Enabling fp16 execution
static inline float datautil::fp32_from_bits(uint32_t w) {
#if defined(__OPENCL_VERSION__)
    return as_float(w);
#elif defined(__CUDA_ARCH__)
    return __uint_as_float((unsigned int) w);
#elif defined(__INTEL_COMPILER)
    return _castu32_f32(w);
#elif defined(_MSC_VER) && (defined(_M_ARM) || defined(_M_ARM64))
    return _CopyFloatFromInt32((__int32) w);
#else
    union {
        uint32_t as_bits;
        float as_value;
    } fp32 = { w };
    return fp32.as_value;
#endif
}

// Enabling fp16 execution
static inline uint32_t datautil::fp32_to_bits(float f) {
#if defined(__OPENCL_VERSION__)
    return as_uint(f);
#elif defined(__CUDA_ARCH__)
    return (uint32_t) __float_as_uint(f);
#elif defined(__INTEL_COMPILER)
    return _castf32_u32(f);
#elif defined(_MSC_VER) && (defined(_M_ARM) || defined(_M_ARM64))
    return (uint32_t) _CopyInt32FromFloat(f);
#else
    union {
        float as_value;
        uint32_t as_bits;
    } fp32 = { f };
    return fp32.as_bits;
#endif
}

#if !defined(__ANDROID__)
// Enabling fp16 execution
static inline uint16_t datautil::fp16_ieee_from_fp32_value(float f) {
 #if defined(__STDC_VERSION__) && (__STDC_VERSION__ >= 199901L) || defined(__GNUC__) && !defined(__STRICT_ANSI__)
     const float scale_to_inf = 0x1.0p+112f;
     const float scale_to_zero = 0x1.0p-110f;
 #else
     const float scale_to_inf = fp32_from_bits(UINT32_C(0x77800000));
     const float scale_to_zero = fp32_from_bits(UINT32_C(0x08800000));
 #endif
     float base = (fabsf(f) * scale_to_inf) * scale_to_zero;
 
     const uint32_t w = fp32_to_bits(f);
     const uint32_t shl1_w = w + w;
     const uint32_t sign = w & UINT32_C(0x80000000);
     uint32_t bias = shl1_w & UINT32_C(0xFF000000);
     if (bias < UINT32_C(0x71000000)) {
         bias = UINT32_C(0x71000000);
     }
 
     base = fp32_from_bits((bias >> 1) + UINT32_C(0x07800000)) + base;
     const uint32_t bits = fp32_to_bits(base);
     const uint32_t exp_bits = (bits >> 13) & UINT32_C(0x00007C00);
     const uint32_t mantissa_bits = bits & UINT32_C(0x00000FFF);
     const uint32_t nonsign = exp_bits + mantissa_bits;
     return (sign >> 16) | (shl1_w > UINT32_C(0xFF000000) ? UINT16_C(0x7E00) : nonsign);
 }
#endif

#if defined(__ANDROID__)
static inline uint16_t datautil::fp16_ieee_from_fp32_hw(float f)
{
    float32x4_t v32 = vdupq_n_f32(f);
    //VCVT F16.F32
    float16x4_t v16 = vcvt_f16_f32(v32);
    __fp16 h = v16[0];
    uint16_t out;
    memcpy(&out, &h, sizeof(out));
    return out;
}
#endif

#if !defined(__ANDROID__) && !defined(__linux__)
static inline uint16_t datautil::fp16_ieee_from_fp32_value_v2(float f) noexcept {
#if defined(__STDC_VERSION__) && (__STDC_VERSION__ >= 199901L) || defined(__GNUC__) && !defined(__STRICT_ANSI__)
    constexpr float scale_to_inf  = 0x1.0p+112f;
    constexpr float scale_to_zero = 0x1.0p-110f;
#else
    constexpr float scale_to_inf  = std::bit_cast<float>(UINT32_C(0x77800000));
    constexpr float scale_to_zero = std::bit_cast<float>(UINT32_C(0x08800000));
#endif
    float base = (std::fabs(f) * scale_to_inf) * scale_to_zero;

    const uint32_t w      = std::bit_cast<uint32_t>(f);
    const uint32_t shl1_w = (w << 1);
    const uint32_t sign   = (w & UINT32_C(0x80000000));
    uint32_t bias         = (shl1_w & UINT32_C(0xFF000000));
    bias = std::max(bias, UINT32_C(0x71000000));

    base = std::bit_cast<float>((bias >> 1) + UINT32_C(0x07800000)) + base;

    const uint32_t bits          = std::bit_cast<uint32_t>(base);
    const uint32_t exp_bits      = (bits >> 13) & UINT32_C(0x00007C00);
    const uint32_t mantissa_bits =  bits        & UINT32_C(0x00000FFF);
    const uint32_t nonsign       = exp_bits + mantissa_bits;

    return static_cast<uint16_t>((sign >> 16) |
             ((shl1_w > UINT32_C(0xFF000000)) ? UINT16_C(0x7E00) : nonsign));
}


bool datautil::float32_to_float16_neon(uint16_t* __restrict dst,
                             const float*   __restrict src,
                             size_t n) noexcept
{
#if defined(__aarch64__) || defined(_M_ARM64)
  #if defined(__ARM_FEATURE_FP16_VECTOR_ARITHMETIC) || defined(__ARM_FEATURE_FP16_SCALAR_ARITHMETIC)
    size_t i = 0;
    constexpr size_t step = 8;
    for (; i + step <= n; i += step) {
        const float32x4_t f0 = vld1q_f32(src + i + 0);
        const float32x4_t f1 = vld1q_f32(src + i + 4);
        const float16x4_t h0 = vcvt_f16_f32(f0);
        const float16x4_t h1 = vcvt_f16_f32(f1);
        const float16x8_t h  = vcombine_f16(h0, h1);
        const uint16x8_t u16 = vreinterpretq_u16_f16(h);
        vst1q_u16(dst + i, u16);
    }
    for (; i < n; ++i) dst[i] = fp16_ieee_from_fp32_value_v2(src[i]);
    return true;
  #else
    (void)dst; (void)src; (void)n; return false;
  #endif
#else
    (void)dst; (void)src; (void)n; return false;
#endif
}


void datautil::float32_to_float16_dispatch(uint16_t* __restrict dst,
                                 const float*   __restrict src,
                                 size_t n) noexcept
{
    if (!float32_to_float16_neon(dst, src, n)) {
        constexpr size_t step = 16;
        size_t i = 0;
        for (; i + step <= n; i += step) {
            dst[i+0]  = fp16_ieee_from_fp32_value_v2(src[i+0]);
            dst[i+1]  = fp16_ieee_from_fp32_value_v2(src[i+1]);
            dst[i+2]  = fp16_ieee_from_fp32_value_v2(src[i+2]);
            dst[i+3]  = fp16_ieee_from_fp32_value_v2(src[i+3]);
            dst[i+4]  = fp16_ieee_from_fp32_value_v2(src[i+4]);
            dst[i+5]  = fp16_ieee_from_fp32_value_v2(src[i+5]);
            dst[i+6]  = fp16_ieee_from_fp32_value_v2(src[i+6]);
            dst[i+7]  = fp16_ieee_from_fp32_value_v2(src[i+7]);

            dst[i+8]  = fp16_ieee_from_fp32_value_v2(src[i+8]);
            dst[i+9]  = fp16_ieee_from_fp32_value_v2(src[i+9]);
            dst[i+10] = fp16_ieee_from_fp32_value_v2(src[i+10]);
            dst[i+11] = fp16_ieee_from_fp32_value_v2(src[i+11]);
            dst[i+12] = fp16_ieee_from_fp32_value_v2(src[i+12]);
            dst[i+13] = fp16_ieee_from_fp32_value_v2(src[i+13]);
            dst[i+14] = fp16_ieee_from_fp32_value_v2(src[i+14]);
            dst[i+15] = fp16_ieee_from_fp32_value_v2(src[i+15]);
        }
        for (; i < n; ++i) dst[i] = fp16_ieee_from_fp32_value_v2(src[i]);
    }
}


void datautil::float32_to_float16_parallel(uint16_t* __restrict dst,
                                 const float*   __restrict src,
                                 size_t n) noexcept
{
    constexpr size_t kParallelThreshold = 8192;
    if (n < kParallelThreshold) {
        float32_to_float16_dispatch(dst, src, n);
        return;
    }
    std::transform(std::execution::par_unseq, src, src + n, dst,
                   [](float x) noexcept -> uint16_t { return fp16_ieee_from_fp32_value_v2(x); });

}
#endif

// Enabling fp16 execution
bool datautil::float32ToFloatN(uint8_t* out,
                       float* in,
                       size_t numElements,
                       uint8_t bitWidth)
  {
      if(numElements == 0) {
          return false;
      }
  
      if(bitWidth == 16){
  #if defined(PARALLEL) && !defined(__ANDROID__) && !defined(__linux__)// wd. Improve performance through std::transform and NEON.
        auto* dst = reinterpret_cast<uint16_t*>(out);  
        float32_to_float16_parallel(dst, in, numElements);
  #else
          uint16_t *temp = (uint16_t *)out;
          for(size_t i = 0; i < numElements; i++){
              #if defined(__ANDROID__)
                  temp[i] = fp16_ieee_from_fp32_hw(in[i]);
              #else
                  temp[i] = fp16_ieee_from_fp32_value(in[i]);
              #endif
          }
  #endif //__hexagon__
      }
      else if(bitWidth == 32) {
          float* outFloat = reinterpret_cast<float*>(out);
          for (size_t i = 0; i < numElements; i++) {
              outFloat[i] = in[i];
          }
      }
      else {
          return false;
      }
  
      return true;
  }

template <typename T_QuantType>
datautil::StatusCode datautil::floatToTfN(
    T_QuantType* out, float* in, int32_t offset, float scale, size_t numElements) {
  static_assert(std::is_unsigned<T_QuantType>::value, "floatToTfN supports unsigned only!");

  if (nullptr == out || nullptr == in) {
    QNN_ERROR("Received a nullptr");
    return StatusCode::INVALID_BUFFER;
  }

  size_t dataTypeSizeInBytes = sizeof(T_QuantType);
  size_t bitWidth            = dataTypeSizeInBytes * g_bitsPerByte;
  double trueBitWidthMax     = pow(2, bitWidth) - 1;
  double encodingMin         = offset * scale;
  double encodingMax         = (trueBitWidthMax + offset) * scale;
  double encodingRange       = encodingMax - encodingMin;
  double avg = trueBitWidthMax / encodingRange;    // zw: optimize.

  for (size_t i = 0; i < numElements; ++i) {
    int quantizedValue = (int)(avg * (in[i] - encodingMin) + 0.5);  // zw: optimze, replace 'round()' with '+ 0.5'.
    if (quantizedValue < 0)
      quantizedValue = 0;
    else if (quantizedValue > (int)trueBitWidthMax)
      quantizedValue = (int)trueBitWidthMax;
    out[i] = static_cast<T_QuantType>(quantizedValue);
  }
  return StatusCode::SUCCESS;
}

template datautil::StatusCode datautil::floatToTfN<uint8_t>(
    uint8_t* out, float* in, int32_t offset, float scale, size_t numElements);

template datautil::StatusCode datautil::floatToTfN<uint16_t>(
    uint16_t* out, float* in, int32_t offset, float scale, size_t numElements);

template <typename T_QuantType>
datautil::StatusCode datautil::tfNToFloat(
    float* out, T_QuantType* in, int32_t offset, float scale, size_t numElements) {
  static_assert(std::is_unsigned<T_QuantType>::value, "tfNToFloat supports unsigned only!");

  if (nullptr == out || nullptr == in) {
    QNN_ERROR("Received a nullptr");
    return StatusCode::INVALID_BUFFER;
  }
  size_t i = 0;
#if defined(__aarch64__) || defined(_M_ARM64)
  // NEON fast path for 8/16-bit unsigned quantized data.
  // Bit-exactness with the scalar double-precision loop below: (in[i] + offset) is an integer of
  // magnitude < 2^24 (guarded by the offset check), so it is exactly representable in float, and
  // its product with the float 'scale' is exact in double (<= 48 significant bits) - i.e. the scalar
  // result is the correctly rounded float of the exact product, which is precisely what a single
  // float multiplication produces. Explicit mul (no FMA) keeps it that way.
  if constexpr (sizeof(T_QuantType) <= 2) {
    if (offset >= -(1 << 23) && offset <= (1 << 23)) {
      const float32x4_t vscale = vdupq_n_f32(scale);
      const int32x4_t   voff   = vdupq_n_s32(offset);
      auto dequant4 = [&](uint32x4_t q) -> float32x4_t {
        const int32x4_t s = vaddq_s32(vreinterpretq_s32_u32(q), voff);
        return vmulq_f32(vcvtq_f32_s32(s), vscale);
      };
      if constexpr (sizeof(T_QuantType) == 1) {
        for (; i + 16 <= numElements; i += 16) {
          const uint8x16_t v  = vld1q_u8(reinterpret_cast<const uint8_t*>(in) + i);
          const uint16x8_t l  = vmovl_u8(vget_low_u8(v));
          const uint16x8_t h  = vmovl_u8(vget_high_u8(v));
          vst1q_f32(out + i +  0, dequant4(vmovl_u16(vget_low_u16(l))));
          vst1q_f32(out + i +  4, dequant4(vmovl_u16(vget_high_u16(l))));
          vst1q_f32(out + i +  8, dequant4(vmovl_u16(vget_low_u16(h))));
          vst1q_f32(out + i + 12, dequant4(vmovl_u16(vget_high_u16(h))));
        }
      } else {
        for (; i + 8 <= numElements; i += 8) {
          const uint16x8_t v = vld1q_u16(reinterpret_cast<const uint16_t*>(in) + i);
          vst1q_f32(out + i + 0, dequant4(vmovl_u16(vget_low_u16(v))));
          vst1q_f32(out + i + 4, dequant4(vmovl_u16(vget_high_u16(v))));
        }
      }
    }
  }
#endif
  for (; i < numElements; i++) {
    double quantizedValue = static_cast<double>(in[i]);
    double offsetDouble   = static_cast<double>(offset);
    out[i]                = static_cast<double>((quantizedValue + offsetDouble) * scale);
  }
  return StatusCode::SUCCESS;
}

template datautil::StatusCode datautil::tfNToFloat<uint8_t>(
    float* out, uint8_t* in, int32_t offset, float scale, size_t numElements);

template datautil::StatusCode datautil::tfNToFloat<uint16_t>(
    float* out, uint16_t* in, int32_t offset, float scale, size_t numElements);

template <typename T_QuantType>
datautil::StatusCode datautil::castToFloat(float* out, T_QuantType* in, size_t numElements) {
  if (nullptr == out || nullptr == in) {
    QNN_ERROR("Received a nullptr");
    return StatusCode::INVALID_BUFFER;
  }
  for (size_t i = 0; i < numElements; i++) {
    out[i] = static_cast<float>(in[i]);
  }
  return StatusCode::SUCCESS;
}

template datautil::StatusCode datautil::castToFloat<uint8_t>(float* out,
                                                             uint8_t* in,
                                                             size_t numElements);

template datautil::StatusCode datautil::castToFloat<uint16_t>(float* out,
                                                              uint16_t* in,
                                                              size_t numElements);

template datautil::StatusCode datautil::castToFloat<uint32_t>(float* out,
                                                              uint32_t* in,
                                                              size_t numElements);

template datautil::StatusCode datautil::castToFloat<uint64_t>(float* out,
                                                              uint64_t* in,
                                                              size_t numElements);

template datautil::StatusCode datautil::castToFloat<int8_t>(float* out,
                                                            int8_t* in,
                                                            size_t numElements);

template datautil::StatusCode datautil::castToFloat<int16_t>(float* out,
                                                             int16_t* in,
                                                             size_t numElements);

template datautil::StatusCode datautil::castToFloat<int32_t>(float* out,
                                                             int32_t* in,
                                                             size_t numElements);

template datautil::StatusCode datautil::castToFloat<int64_t>(float* out,
                                                             int64_t* in,
                                                             size_t numElements);

template <typename T_QuantType>
datautil::StatusCode datautil::castFromFloat(T_QuantType* out, float* in, size_t numElements) {
  if (nullptr == out || nullptr == in) {
    QNN_ERROR("Received a nullptr");
    return StatusCode::INVALID_BUFFER;
  }
  for (size_t i = 0; i < numElements; i++) {
    out[i] = static_cast<T_QuantType>(in[i]);
  }
  return StatusCode::SUCCESS;
}

template datautil::StatusCode datautil::castFromFloat<uint8_t>(uint8_t* out,
                                                               float* in,
                                                               size_t numElements);

template datautil::StatusCode datautil::castFromFloat<uint16_t>(uint16_t* out,
                                                                float* in,
                                                                size_t numElements);

template datautil::StatusCode datautil::castFromFloat<uint32_t>(uint32_t* out,
                                                                float* in,
                                                                size_t numElements);

template datautil::StatusCode datautil::castFromFloat<uint64_t>(uint64_t* out,
                                                                float* in,
                                                                size_t numElements);

template datautil::StatusCode datautil::castFromFloat<int8_t>(int8_t* out,
                                                              float* in,
                                                              size_t numElements);

template datautil::StatusCode datautil::castFromFloat<int16_t>(int16_t* out,
                                                               float* in,
                                                               size_t numElements);

template datautil::StatusCode datautil::castFromFloat<int32_t>(int32_t* out,
                                                               float* in,
                                                               size_t numElements);

template datautil::StatusCode datautil::castFromFloat<int64_t>(int64_t* out,
                                                               float* in,
                                                               size_t numElements);