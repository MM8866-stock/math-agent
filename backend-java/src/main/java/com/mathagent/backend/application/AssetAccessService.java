/**
 * 模块职责：Java
 * 后端迁移实现（backend-java/src/main/java/com/mathagent/backend/application/AssetAccessService.java）。
 */
package com.mathagent.backend.application;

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
  private final AssetQueries assets;
  private final AuthorizedAssetReader reader;

  /** 注入只读取数与安全读取器。 */
  public AssetAccessService(AssetQueries assets, AuthorizedAssetReader reader) {
    this.assets = assets;
    this.reader = reader;
  }

  /** 已授权并核验完成的资产：控制器用它组装响应头，用完必须关闭。 */
  public record Served(OpenedAsset opened, AuthorizedAsset asset) implements AutoCloseable {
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
      return new Served(reader.open(asset), asset);
    } catch (AuthorizedAssetReader.NotFound error) {
      throw new StandardPdfNotFound();
    } catch (AuthorizedAssetReader.Mismatch error) {
      throw new VersionConflict();
    } catch (AuthorizedAssetReader.StorageAccessException error) {
      // 平台不支持安全打开或其它读取失败：失败关闭，不用普通读取顶上。
      throw new StorageUnavailable();
    }
  }

  /** 试卷标准 PDF 不可用：与 Python 同码同消息。 */
  public static final class StandardPdfNotFound extends RuntimeException {}

  /** 字节与授权时记录的不一致：与 Python {@code VERSION_CONFLICT} 同码。 */
  public static final class VersionConflict extends RuntimeException {}

  /** 平台不支持安全打开：失败关闭，不用普通读取顶上。 */
  public static final class StorageUnavailable extends RuntimeException {}
}
