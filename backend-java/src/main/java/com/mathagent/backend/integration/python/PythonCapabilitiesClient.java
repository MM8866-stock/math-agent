/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/integration/python/PythonCapabilitiesClient.java）。
 */
package com.mathagent.backend.integration.python;

import com.mathagent.contracts.pythoncapabilities.v1.BatchKey;
import com.mathagent.contracts.pythoncapabilities.v1.DeletionSummary;
import com.mathagent.contracts.pythoncapabilities.v1.GetRecognitionOptionsRequest;
import com.mathagent.contracts.pythoncapabilities.v1.ImportJobView;
import com.mathagent.contracts.pythoncapabilities.v1.ItemKey;
import com.mathagent.contracts.pythoncapabilities.v1.JobKey;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportBatchesRequest;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportBatchesResponse;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportJobsRequest;
import com.mathagent.contracts.pythoncapabilities.v1.ListImportJobsResponse;
import com.mathagent.contracts.pythoncapabilities.v1.PagePreview;
import com.mathagent.contracts.pythoncapabilities.v1.PagePreviewRequest;
import com.mathagent.contracts.pythoncapabilities.v1.PythonCapabilitiesV1Grpc;
import com.mathagent.contracts.pythoncapabilities.v1.RecognitionOptions;
import com.mathagent.contracts.pythoncapabilities.v1.ReprocessImportJobRequest;
import com.mathagent.contracts.pythoncapabilities.v1.SubmitZjwBatchRequest;
import com.mathagent.contracts.pythoncapabilities.v1.ZjwBatchView;
import io.grpc.ManagedChannel;
import io.grpc.ManagedChannelBuilder;
import io.grpc.Metadata;
import io.grpc.StatusRuntimeException;
import io.grpc.stub.MetadataUtils;
import java.util.concurrent.TimeUnit;
import java.util.function.Function;
import java.util.regex.Pattern;

/**
 * 两条只读 RPC 的真实 TCP 客户端。
 *
 * <p>原样转发入口 Bearer 与入口生成的关联 ID；绝对 deadline 5 秒、普通响应上限 2 MiB、零重试、明文回环； 失败只经 {@link RpcErrorMapper}
 * 映射为 HTTP，不在此处补默认值、不重试、不触发任何写操作。
 */
public final class PythonCapabilitiesClient implements AutoCloseable {
  public static final int MAX_RESPONSE_BYTES = RpcProjection.MAX_RESPONSE_BYTES;
  // 二进制响应（页面预览图）单独放宽；JSON 投影仍各自校验 2 MiB 上限。
  private static final int MAX_BINARY_BYTES = 16 * 1024 * 1024;
  private static final long DEADLINE_MILLIS = 5000;
  // 与 Python 侧 grpc.max_metadata_size 对齐：9 KiB 业务详情必须由 MAX_DETAIL_BYTES
  // 判定为协议错误，而不是被传输层的 8 KiB 默认值提前截断。
  private static final int MAX_METADATA_BYTES = 16384;
  private static final Pattern TARGET =
      Pattern.compile("[A-Za-z0-9][A-Za-z0-9._-]{0,62}:[0-9]{1,5}");
  private static final Metadata.Key<String> AUTHORIZATION =
      Metadata.Key.of("authorization", Metadata.ASCII_STRING_MARSHALLER);
  private static final Metadata.Key<String> REQUEST_ID =
      Metadata.Key.of("x-request-id", Metadata.ASCII_STRING_MARSHALLER);

  private final ManagedChannel channel;
  private final PythonCapabilitiesV1Grpc.PythonCapabilitiesV1BlockingStub stub;

  /** 按 host:port 目标建明文通道并关闭重试；目标格式不合法时直接失败。 */
  public PythonCapabilitiesClient(String target) {
    if (target == null || !TARGET.matcher(target).matches()) {
      throw new IllegalStateException("PYTHON_RPC_TARGET_INVALID");
    }
    this.channel =
        ManagedChannelBuilder.forTarget(target)
            .usePlaintext()
            .disableRetry()
            .maxInboundMessageSize(MAX_BINARY_BYTES)
            .maxInboundMetadataSize(MAX_METADATA_BYTES)
            .build();
    this.stub = PythonCapabilitiesV1Grpc.newBlockingStub(channel);
  }

  /** 只读调用 list_import_jobs，返回原始响应，由调用方负责投影。 */
  public ListImportJobsResponse listImportJobs(
      RpcCallContext context, ListImportJobsRequest request) {
    ListImportJobsResponse response = call(context, prepared -> prepared.listImportJobs(request));
    requireSize(response.getSerializedSize(), context);
    return response;
  }

  public ImportJobView getImportJob(RpcCallContext context, JobKey request) {
    ImportJobView view = call(context, prepared -> prepared.getImportJob(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /** 只读调用 get_import_batch，返回原始响应，由调用方负责投影。 */
  public ZjwBatchView getImportBatch(RpcCallContext context, BatchKey request) {
    ZjwBatchView view = call(context, prepared -> prepared.getImportBatch(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /** 只读调用 list_import_batches，返回原始响应，由调用方负责投影。 */
  public ListImportBatchesResponse listImportBatches(
      RpcCallContext context, ListImportBatchesRequest request) {
    ListImportBatchesResponse response =
        call(context, prepared -> prepared.listImportBatches(request));
    requireSize(response.getSerializedSize(), context);
    return response;
  }

  /** 开始批次执行；**非幂等**，通道已 disableRetry，客户端不重放。 */
  public ZjwBatchView startImportBatch(RpcCallContext context, BatchKey request) {
    ZjwBatchView view = call(context, prepared -> prepared.startImportBatch(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /** 继续暂停中的批次执行；**非幂等**，客户端不重放。 */
  public ZjwBatchView resumeImportBatch(RpcCallContext context, BatchKey request) {
    ZjwBatchView view = call(context, prepared -> prepared.resumeImportBatch(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /** 取消批次执行（非取消发现）；幂等由 Python 侧按批次状态判定，客户端不重试。 */
  public ZjwBatchView cancelImportBatchExecution(RpcCallContext context, BatchKey request) {
    ZjwBatchView view = call(context, prepared -> prepared.cancelImportBatchExecution(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /** 重试失败批次项；**非幂等**，客户端不重放。 */
  public ZjwBatchView retryImportBatchItem(RpcCallContext context, ItemKey request) {
    ZjwBatchView view = call(context, prepared -> prepared.retryImportBatchItem(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /**
   * 提交组卷网发现批次；**非幂等**。
   *
   * <p>通道已 `disableRetry()`：响应丢失时不得自动重放，重放会创建第二个批次。
   */
  public ZjwBatchView submitZjwBatch(RpcCallContext context, SubmitZjwBatchRequest request) {
    ZjwBatchView view = call(context, prepared -> prepared.submitZjwBatch(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /** 请求取消批次发现；幂等由 Python 侧按批次状态判定，客户端不重试。 */
  public ZjwBatchView cancelImportDiscovery(RpcCallContext context, BatchKey request) {
    ZjwBatchView view = call(context, prepared -> prepared.cancelImportDiscovery(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /** 请求取消导入任务；幂等由 Python 侧按任务状态判定，客户端不重试。 */
  public ImportJobView cancelImportJob(RpcCallContext context, JobKey request) {
    ImportJobView view = call(context, prepared -> prepared.cancelImportJob(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /** 重试失败的导入任务并重新排队；**非幂等**，客户端不重试。 */
  public ImportJobView retryImportJob(RpcCallContext context, JobKey request) {
    ImportJobView view = call(context, prepared -> prepared.retryImportJob(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /** 只读调用 get_recognition_options，返回原始响应，由调用方负责投影。 */
  public RecognitionOptions getRecognitionOptions(
      RpcCallContext context, GetRecognitionOptionsRequest request) {
    RecognitionOptions options = call(context, prepared -> prepared.getRecognitionOptions(request));
    requireSize(options.getSerializedSize(), context);
    return options;
  }

  /** 按指定模式新建重处理子任务；**非幂等**，客户端不重试。 */
  public ImportJobView reprocessImportJob(
      RpcCallContext context, ReprocessImportJobRequest request) {
    ImportJobView view = call(context, prepared -> prepared.reprocessImportJob(request));
    requireSize(view.getSerializedSize(), context);
    return view;
  }

  /** 管理员删除整条导入记录；幂等由 Python 侧按任务状态判定，客户端不重试。 */
  public DeletionSummary deleteImportJob(RpcCallContext context, JobKey request) {
    DeletionSummary summary = call(context, prepared -> prepared.deleteImportJob(request));
    requireSize(summary.getSerializedSize(), context);
    return summary;
  }

  /** 按页号取原页预览 PNG；渲染在 Python 侧完成。 */
  public PagePreview getImportPagePreview(RpcCallContext context, PagePreviewRequest request) {
    PagePreview preview = call(context, prepared -> prepared.getImportPagePreview(request));
    if (preview.getSerializedSize() > MAX_BINARY_BYTES) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
    return preview;
  }

  /** 单条响应超出上限时按协议错误处理，不做截断。 */
  private static void requireSize(int size, RpcCallContext context) {
    if (size > MAX_RESPONSE_BYTES) {
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 统一附加鉴权与关联 ID 头、设置 5 秒绝对 deadline，并把 gRPC 失败映射为 HTTP。 */
  private <T> T call(
      RpcCallContext context,
      Function<PythonCapabilitiesV1Grpc.PythonCapabilitiesV1BlockingStub, T> invocation) {
    Metadata headers = new Metadata();
    headers.put(AUTHORIZATION, context.authorization());
    headers.put(REQUEST_ID, context.requestId());
    var prepared =
        stub.withInterceptors(MetadataUtils.newAttachHeadersInterceptor(headers))
            .withDeadlineAfter(DEADLINE_MILLIS, TimeUnit.MILLISECONDS);
    try {
      return invocation.apply(prepared);
    } catch (StatusRuntimeException error) {
      throw RpcErrorMapper.toFailure(error, context.requestId());
    } catch (RuntimeException error) {
      // 本地编解码/参数失败：同样 fail closed，不转发原始异常文本。
      throw RpcErrorMapper.gateway("RPC_PROTOCOL_ERROR", context.requestId());
    }
  }

  /** 关闭 gRPC 通道；等待 5 秒后强制关闭，保证容器退出不挂起。 */
  @Override
  public void close() {
    channel.shutdown();
    try {
      if (!channel.awaitTermination(5, TimeUnit.SECONDS)) {
        channel.shutdownNow();
      }
    } catch (InterruptedException error) {
      Thread.currentThread().interrupt();
      channel.shutdownNow();
    }
  }
}
