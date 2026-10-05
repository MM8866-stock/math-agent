/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/AssetAccessService.java）。
 */
package com.mathagent.backend.application;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.mathagent.backend.integration.storage.AuthorizedAsset;
import com.mathagent.backend.integration.storage.AuthorizedAssetReader;
import com.mathagent.backend.integration.storage.OpenedAsset;
import com.mathagent.backend.persistence.AssetQueries;
import java.io.IOException;
import java.util.UUID;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

/**
 * 已有资产读取的授权层，对照 Python {@code app/api/papers.py}、{@code question_figures.py}、{@code imports.py}、
 * {@code reviews.py} 各自「先查行、再解析存储键」的链路。
 *
 * <p>这里只把数据库行翻译成 {@link AuthorizedAsset}：客户端永远给不出磁盘路径，读取器也只接受这个值对象。 授权失败与打开失败都收敛成各自的稳定异常，由 {@code
 * ApiErrors} 映射成 Python 原有的码与消息。
 */
@Service
public class AssetAccessService {
  /** 与 Python {@code MAX_IMAGE_BYTES} 一致：题图与预览图的上限都是 8 MiB。 */
  private static final long MAX_IMAGE_BYTES = 8L * 1024 * 1024;

  private static final ObjectMapper JSON = new ObjectMapper();

  private final AssetQueries assets;
  private final AuthorizedAssetReader reader;

  /** 注入只读取数与安全读取器。 */
  public AssetAccessService(AssetQueries assets, AuthorizedAssetReader reader) {
    this.assets = assets;
    this.reader = reader;
  }

  /** 已授权并核验完成的资产：控制器用它组装响应头，用完必须关闭。 */
  public record Served(OpenedAsset opened, AuthorizedAsset asset, String disposition)
      implements AutoCloseable {
    /** 释放文件句柄。 */
    @Override
    public void close() throws IOException {
      opened.close();
    }
  }

  /**
   * 试卷标准 PDF：试卷不存在与「试卷没有可用标准文件」是两条不同的 404。
   *
   * <p>对照 Python {@code get_paper_standard_pdf}：先 {@code paper_or_404}，再判 {@code standard_file_id}，
   * 最后取文件行；路径越界或不是普通文件也走同一条消息。
   */
  @Transactional(readOnly = true)
  public Served openPaperStandardPdf(UUID paperId) {
    AssetQueries.PaperFile paper = assets.paperFile(paperId);
    if (paper == null) throw new PaperService.PaperNotFound();
    if (paper.standardFileId() == null) throw new StandardPdfNotFound();
    AssetQueries.FileRow file = assets.file(paper.standardFileId());
    if (file == null) throw new StandardPdfNotFound();
    try {
      AuthorizedAsset asset =
          new AuthorizedAsset(
              file.storageKey(), "application/pdf", null, null, file.originalFilename());
      return new Served(reader.open(asset), asset, "inline");
    } catch (AuthorizedAssetReader.NotFound error) {
      throw new StandardPdfNotFound();
    } catch (AuthorizedAssetReader.Mismatch error) {
      throw new VersionConflict();
    } catch (AuthorizedAssetReader.StorageAccessException error) {
      // 平台不支持安全打开或其它读取失败：失败关闭，不用普通读取顶上。
      throw new StorageUnavailable();
    }
  }

  /**
   * 题图：先要求题目确实关联了该产物，再按产物类型分流。
   *
   * <p>对照 Python {@code get_question_figure}：{@code mineru_image} 直接回原图（带 inline 文件名）； {@code
   * question_figure} 必须先过来源元数据、{@code checksum == files.sha256} 与 8MiB 上限，再在读取器里 用同一句柄核验实读摘要，且响应不带
   * Content-Disposition。
   */
  @Transactional(readOnly = true)
  public Served openQuestionFigure(UUID questionId, UUID artifactId) {
    if (!assets.figureReference(questionId, artifactId)) throw new QuestionFigureNotFound();
    AssetQueries.ArtifactRow artifact = assets.artifact(artifactId);
    if (artifact == null) throw new QuestionFigureNotFound();
    AssetQueries.FileRow file = assets.file(artifact.fileId());
    if ("mineru_image".equals(artifact.artifactType())) {
      requireImage(file);
      AuthorizedAsset asset =
          new AuthorizedAsset(
              file.storageKey(), file.mimeType(), null, null, file.originalFilename());
      return open(asset, "inline", QuestionFigureNotFound::new);
    }
    if (!"question_figure".equals(artifact.artifactType())) throw new QuestionFigureNotFound();
    if (file == null || file.sizeBytes() > MAX_IMAGE_BYTES) {
      throw new QuestionFigureVerificationFailed();
    }
    // 来源元数据必须先齐备，否则连字节都不该读。
    if (!verifiedMetadata(artifact, file)) throw new QuestionFigureVerificationFailed();
    requireImage(file);
    AuthorizedAsset asset =
        new AuthorizedAsset(
            file.storageKey(),
            file.mimeType(),
            file.sizeBytes(),
            artifact.checksum(),
            file.originalFilename());
    // question_figure 分支的响应不带 Content-Disposition。
    return open(asset, null, QuestionFigureVerificationFailed::new);
  }

  /** 打开并按失败类型映射；{@code notFound} 决定「未找到」用哪个异常。 */
  private Served open(
      AuthorizedAsset asset,
      String disposition,
      java.util.function.Supplier<RuntimeException> notFound) {
    try {
      return new Served(reader.open(asset), asset, disposition);
    } catch (AuthorizedAssetReader.NotFound error) {
      throw notFound.get();
    } catch (AuthorizedAssetReader.Mismatch error) {
      throw new VersionConflict();
    } catch (AuthorizedAssetReader.StorageAccessException error) {
      throw new StorageUnavailable();
    }
  }

  /** 只有 {@code image/*} 的文件行才能作为题图响应；其余按未找到处理。 */
  private static void requireImage(AssetQueries.FileRow file) {
    if (file == null || file.mimeType() == null || !file.mimeType().startsWith("image/")) {
      throw new QuestionFigureNotFound();
    }
  }

  /** 来源元数据与原件摘要的一致性判定，逐条对齐 Python {@code referenced_figure_bytes} 的前置条件。 */
  private static boolean verifiedMetadata(
      AssetQueries.ArtifactRow artifact, AssetQueries.FileRow file) {
    JsonNode metadata = parse(artifact.metadataJson());
    String derivedFrom = text(metadata, "derived_from");
    return ("confirmed_part_png".equals(derivedFrom) || "zjw_content_asset".equals(derivedFrom))
        && !blank(text(metadata, "source_part_id"))
        && !blank(text(metadata, "bundle_hash"))
        && !blank(text(metadata, "question_key"))
        && artifact.checksum() != null
        && artifact.checksum().equals(file.sha256());
  }

  /** 宽松解析产物元数据文本；缺失或非法都按空对象处理。 */
  private static JsonNode parse(String value) {
    if (value == null) return null;
    try {
      return JSON.readTree(value);
    } catch (JsonProcessingException error) {
      return null;
    }
  }

  private static String text(JsonNode node, String field) {
    if (node == null || !node.isObject()) return null;
    JsonNode value = node.get(field);
    return value != null && value.isTextual() ? value.asText() : null;
  }

  private static boolean blank(String value) {
    return value == null || value.isEmpty();
  }

  /** 题图不可用：与 Python 同码同消息。 */
  public static final class QuestionFigureNotFound extends RuntimeException {}

  /** 题图来源或字节与授权时记录不符：与 Python 同码同消息。 */
  public static final class QuestionFigureVerificationFailed extends RuntimeException {}

  /** 试卷标准 PDF 不可用：与 Python 同码同消息。 */
  public static final class StandardPdfNotFound extends RuntimeException {}

  /** 字节与授权时记录的不一致：与 Python {@code VERSION_CONFLICT} 同码。 */
  public static final class VersionConflict extends RuntimeException {}

  /** 平台不支持安全打开：失败关闭，不用普通读取顶上。 */
  public static final class StorageUnavailable extends RuntimeException {}
}
