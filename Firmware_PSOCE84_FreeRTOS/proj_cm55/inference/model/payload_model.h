/*
* ImagiNet Compiler 5.10.5309.0+9f549df023aad36f34e80e96eb9d3b3d3585079d
* Copyright © 2023- Imagimob AB, All Rights Reserved.
* 
* Generated at 11/13/2026 10:26:10 AM UTC. Any changes will be lost.
* 
* Model ID  f9484853-8242-44e6-8a45-92a81a87777a
* 
* Memory    Size                      Efficiency
* Buffers   8 bytes (RAM)             100%
* State     16384 bytes (RAM)         100%
* Readonly  17980 bytes (Flash)       100%
* 
* Exported functions:
* 
*  @param data_in raw_current_a. Input float[55,1].
*  @param data_out grams. Output float[1].
*  @return IPWIN_RET_SUCCESS (0) or IPWIN_RET_NODATA (-1), IPWIN_RET_ERROR (-2), IPWIN_RET_STREAMEND (-3)
*  int PAYLOAD_compute(const float *data_in, float *data_out);
* 
*  @description: Closes and flushes streams, free any heap allocated memory.
*  void PAYLOAD_finalize(void);
* 
*  @description: Resets windows and neural networks(i.e. RNNs) to initial state.
*  @return IPWIN_RET_SUCCESS (0) or IPWIN_RET_NODATA (-1), IPWIN_RET_ERROR (-2), IPWIN_RET_STREAMEND (-3)
*  int PAYLOAD_soft_reset(void);
* 
*  @description: Initializes buffers to initial state.
*  @return IPWIN_RET_SUCCESS (0) or IPWIN_RET_NODATA (-1), IPWIN_RET_ERROR (-2), IPWIN_RET_STREAMEND (-3)
*  int PAYLOAD_init(void);
* 
* 
* Disclaimer:
*   The generated code relies on the optimizations done by the C compiler.
*   For example many for-loops of length 1 must be removed by the optimizer.
*   This can only be done if the functions are inlined and simplified.
*   Check disassembly if unsure.
*   tl;dr Compile using gcc with -O3 or -Ofast
* 
* Notes:
* 	-> This code was generated with DEEPCRAFT Model Converter CLI using:
* 		ml-coretools 3.1.0.9404.
* 		tensorflow 2.19.0.
* 	-> This code requires the following Modus Toolbox libraries (add them to your
* 	project using the Library Manager):
* 		ml-middleware 3.2.0.
* 		ml-tflite-micro 3.2.0.
*/

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include "mtb_ml_model.h"
#define PAYLOAD_API_FUNCTION

typedef int8_t q7_t;         // 8-bit fractional data type in Q1.7 format.
typedef int16_t q15_t;       // 16-bit fractional data type in Q1.15 format.
typedef int32_t q31_t;       // 32-bit fractional data type in Q1.31 format.
typedef int64_t q63_t;       // 64-bit fractional data type in Q1.63 format.
typedef float timestamp_t;

// Model GUID (16 bytes)
#define PAYLOAD_MODEL_ID {0x53, 0x48, 0x48, 0xf9, 0x42, 0x82, 0xe6, 0x44, 0x8a, 0x45, 0x92, 0xa8, 0x1a, 0x87, 0x77, 0x7a}


// First nibble is bit encoding, second nibble is number of bytes
#define IMAGINET_TYPES_NONE	(0x0)
#define IMAGINET_TYPES_FLOAT32	(0x14)
#define IMAGINET_TYPES_FLOAT64	(0x18)
#define IMAGINET_TYPES_INT8	(0x21)
#define IMAGINET_TYPES_INT16	(0x22)
#define IMAGINET_TYPES_INT32	(0x24)
#define IMAGINET_TYPES_INT64	(0x28)
#define IMAGINET_TYPES_Q7	(0x31)
#define IMAGINET_TYPES_Q15	(0x32)
#define IMAGINET_TYPES_Q31	(0x34)
#define IMAGINET_TYPES_BOOL	(0x41)
#define IMAGINET_TYPES_STRING	(0x54)
#define IMAGINET_TYPES_D8	(0x61)
#define IMAGINET_TYPES_D16	(0x62)
#define IMAGINET_TYPES_D32	(0x64)
#define IMAGINET_TYPES_UINT8	(0x71)
#define IMAGINET_TYPES_UINT16	(0x72)
#define IMAGINET_TYPES_UINT32	(0x74)
#define IMAGINET_TYPES_UINT64	(0x78)


#define PAYLOAD_COMPUTE_INPUTS (1)
#define PAYLOAD_COMPUTE_OUTPUTS (1)
#define PAYLOAD_COMPUTE_IN_TYPE float
#define PAYLOAD_COMPUTE_IN_TYPE_ID IMAGINET_TYPES_FLOAT32
#define PAYLOAD_COMPUTE_OUT_TYPE float
#define PAYLOAD_COMPUTE_OUT_TYPE_ID IMAGINET_TYPES_FLOAT32
#define PAYLOAD_COMPUTE_OUT_NO_COPY false

// data_in [55,1] (220 bytes)
#define PAYLOAD_DATA_IN_RANK (2)
#define PAYLOAD_DATA_IN_SHAPE ((int[]){1, 55})
#define PAYLOAD_DATA_IN_COUNT (55)
#define PAYLOAD_DATA_IN_BYTES (220)
#define PAYLOAD_DATA_IN_TYPE float
#define PAYLOAD_DATA_IN_TYPE_ID IMAGINET_TYPES_FLOAT32
#define PAYLOAD_DATA_IN_SHIFT 0
#define PAYLOAD_DATA_IN_OFFSET 0
#define PAYLOAD_DATA_IN_SCALE 1
#define PAYLOAD_DATA_IN_SYMBOLS { }

// data_out [1] (4 bytes)
#define PAYLOAD_DATA_OUT_RANK (1)
#define PAYLOAD_DATA_OUT_SHAPE ((int[]){1})
#define PAYLOAD_DATA_OUT_COUNT (1)
#define PAYLOAD_DATA_OUT_BYTES (4)
#define PAYLOAD_DATA_OUT_TYPE float
#define PAYLOAD_DATA_OUT_TYPE_ID IMAGINET_TYPES_FLOAT32
#define PAYLOAD_DATA_OUT_SHIFT 0
#define PAYLOAD_DATA_OUT_OFFSET 0
#define PAYLOAD_DATA_OUT_SCALE 1
#define PAYLOAD_DATA_OUT_SYMBOLS { }

#define PAYLOAD_KEY_MAX (6)

#define PAYLOAD_MODEL_RNN false

// Return codes
#define PAYLOAD_RET_SUCCESS 0
#define PAYLOAD_RET_NODATA -1
#define PAYLOAD_RET_ERROR -2
#define PAYLOAD_RET_STREAMEND -3

#define IPWIN_RET_SUCCESS 0
#define IPWIN_RET_NODATA -1
#define IPWIN_RET_ERROR -2
#define IPWIN_RET_STREAMEND -3

// Exported methods
int PAYLOAD_compute(const float *restrict data_in, float *restrict data_out);
void PAYLOAD_finalize(void);
int PAYLOAD_soft_reset(void);
int PAYLOAD_init(void);

// Symbol PAYLOAD_PROFILING must be defined to enable profiling of models
// Symbol PAYLOAD_PROFILING_LOG will enable printing the raw outputs of neural networks
/// @brief This method will print the region profiling results
void PAYLOAD_print_region_profiling(void);
/// @brief Point this function pointer to your custom tick count function. This should populate the value pointed to by val with the current tick count.
extern int (*PAYLOAD_get_ticks_ptr)(uint64_t*);

/// @brief This method will print neural network inference profiling results
void PAYLOAD_mtb_models_profile_log();
/// @brief This method will print neural network information
void PAYLOAD_mtb_models_print_info();
extern uint8_t PAYLOAD_mtb_models_count;
extern mtb_ml_model_t* PAYLOAD_mtb_models[];

// Profiling regions
#ifdef PAYLOAD_PROFILING
    #define PAYLOAD_REGIONS_COUNT 3
    #define PAYLOAD_REGIONS_NAMES {\
    	"SET INPUT 0",\
    	"INVOKE ACC255_132G",\
    	"GET OUTPUT 0",\
    }
    #define PAYLOAD_REGIONS_NOTES {\
    	NULL,\
    	"See the model CPU/NPU cycles breakdown.",\
    	NULL,\
    }
#else
    #define PAYLOAD_REGIONS_COUNT 0
    #define PAYLOAD_REGIONS_NAMES {}
    #define PAYLOAD_REGIONS_NOTES {}
#endif

// Call macros — invoke any exported function via a void* array of arguments
#define PAYLOAD_COMPUTE_PTR(a) PAYLOAD_compute((const float *)(a)[0], (float *)(a)[1])
#define PAYLOAD_FINALIZE_PTR(a) PAYLOAD_finalize()
#define PAYLOAD_SOFT_RESET_PTR(a) PAYLOAD_soft_reset()
#define PAYLOAD_INIT_PTR(a) PAYLOAD_init()

typedef enum {
    PAYLOAD_PARAM_UNDEFINED = 0,
    PAYLOAD_PARAM_INPUT = 1,
    PAYLOAD_PARAM_OUTPUT = 2,
    PAYLOAD_PARAM_REFERENCE = 3,
    PAYLOAD_PARAM_HANDLE = 7,
    PAYLOAD_PARAM_CALLBACK = 8,
    PAYLOAD_PARAM_OUTPUT_REF = 18,
} PAYLOAD_param_attrib;

typedef char *label_text_t;

typedef struct {
    char* name;
    int size;
    label_text_t *labels;
} PAYLOAD_shape_dim;

typedef struct {
    char* name;
    PAYLOAD_param_attrib attrib;
    int32_t rank;
    PAYLOAD_shape_dim *shape;
    int32_t count;
    int32_t bytes;
    int32_t type_id;
    float frequency;
    int shift;
    float scale;
    long offset;
} PAYLOAD_param_def;

typedef enum {
    PAYLOAD_FUNC_ATTRIB_NONE = 0,
    PAYLOAD_FUNC_ATTRIB_CAN_FAIL = 1,
    PAYLOAD_FUNC_ATTRIB_PUBLIC = 2,
    PAYLOAD_FUNC_ATTRIB_INIT = 4,
    PAYLOAD_FUNC_ATTRIB_DESTRUCTOR = 8,
} PAYLOAD_func_attrib;

typedef struct {
    char* name;
    char* description;
    void* fn_ptr;
    PAYLOAD_func_attrib attrib;
    int32_t param_count;
    PAYLOAD_param_def *param_list;
} PAYLOAD_func_def;

typedef struct {
    uint32_t size;
    uint32_t peak_usage;
} PAYLOAD_mem_usage;

typedef enum {
    PAYLOAD_API_TYPE_UNDEFINED = 0,
    PAYLOAD_API_TYPE_FUNCTION = 1,
    PAYLOAD_API_TYPE_QUEUE = 2,
    PAYLOAD_API_TYPE_QUEUE_TIME = 3,
    PAYLOAD_API_TYPE_USER_DEFINED = 4,
} PAYLOAD_api_type;

typedef struct {
    uint32_t api_ver;
    uint8_t id[16];
    PAYLOAD_api_type api_type;
    char* prefix;
    PAYLOAD_mem_usage buffer_mem;
    PAYLOAD_mem_usage static_mem;
    PAYLOAD_mem_usage readonly_mem;
    int32_t func_count;
    PAYLOAD_func_def *func_list;
} PAYLOAD_api_def;

PAYLOAD_api_def *PAYLOAD_api(void);

#define PAYLOAD_INPUT_META_COUNT 1
#define PAYLOAD_OUTPUT_META_COUNT 1
#define PAYLOAD_INPUT_META(i) ((PAYLOAD_param_def*)(&PAYLOAD_api()->func_list[0].param_list[(i)]))
#define PAYLOAD_OUTPUT_META(i) ((PAYLOAD_param_def*)(&PAYLOAD_api()->func_list[0].param_list[(i) + 1]))

