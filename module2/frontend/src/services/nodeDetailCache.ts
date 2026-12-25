/**
 * 节点详情预加载缓存服务
 *
 * 功能：
 * 1. 监听节点悬停事件，在用户悬停时静默预加载详情数据
 * 2. 缓存预加载结果，用户点击时直接读取缓存
 * 3. 支持缓存过期机制，避免数据陈旧
 */

import type { NodeDetailData } from '../types';
import { api } from '../services/api';

interface CacheEntry {
  data: NodeDetailData;
  timestamp: number;
}

const CACHE_TTL = 5 * 60 * 1000; // 缓存有效期 5 分钟
const MAX_CACHE_SIZE = 20; // 最大缓存条目数

class NodeDetailCacheService {
  private cache: Map<string, CacheEntry> = new Map();
  private pendingRequests: Map<string, Promise<NodeDetailData | null>> = new Map();
  private abortControllers: Map<string, AbortController> = new Map();

  /**
   * 生成缓存 key
   */
  private getCacheKey(nodeId: string, nodeName: string, path?: string): string {
    return `${nodeId}|${nodeName}|${path || ''}`;
  }

  /**
   * 获取缓存的数据
   */
  get(nodeId: string, nodeName: string, path?: string): NodeDetailData | null {
    const key = this.getCacheKey(nodeId, nodeName, path);
    const entry = this.cache.get(key);

    if (!entry) return null;

    // 检查是否过期
    if (Date.now() - entry.timestamp > CACHE_TTL) {
      this.cache.delete(key);
      return null;
    }

    return entry.data;
  }

  /**
   * 预加载节点详情（静默执行，不显示 loading）
   * 返回 Promise，数据准备好后自动缓存
   */
  preload(nodeId: string, nodeName: string, path?: string): void {
    const key = this.getCacheKey(nodeId, nodeName, path);

    // 1. 如果已有缓存且未过期，跳过
    if (this.get(nodeId, nodeName, path)) {
      return;
    }

    // 2. 如果已有正在进行的请求，跳过
    if (this.pendingRequests.has(key)) {
      return;
    }

    // 3. 取消该节点之前的预加载请求（如果有）
    this.cancelPreload(nodeId);

    // 4. 创建新的预加载请求
    const abortController = new AbortController();
    this.abortControllers.set(key, abortController);

    const promise = api.getNodeDetail(nodeId, nodeName, path, abortController.signal)
      .then(data => {
        this.set(nodeId, nodeName, path, data);
        return data;
      })
      .catch((err: Error) => {
        // 忽略取消错误
        if (err.name === 'CanceledError') {
          return null;
        }
        console.warn('[NodeDetailCache] 预加载失败:', err);
        return null;
      })
      .finally(() => {
        this.pendingRequests.delete(key);
        this.abortControllers.delete(key);
      });

    this.pendingRequests.set(key, promise);
  }

  /**
   * 设置缓存
   */
  set(nodeId: string, nodeName: string, path: string | undefined, data: NodeDetailData): void {
    const key = this.getCacheKey(nodeId, nodeName, path);

    // 如果缓存已满，删除最老的条目
    if (this.cache.size >= MAX_CACHE_SIZE) {
      const oldestKey = this.cache.keys().next().value;
      if (oldestKey) {
        this.cache.delete(oldestKey);
      }
    }

    this.cache.set(key, {
      data,
      timestamp: Date.now(),
    });
  }

  /**
   * 取消预加载
   */
  cancelPreload(nodeId: string): void {
    // 取消所有与该节点相关的请求
    for (const [key, controller] of this.abortControllers) {
      if (key.startsWith(`${nodeId}|`)) {
        controller.abort();
        this.abortControllers.delete(key);
        this.pendingRequests.delete(key);
      }
    }
  }

  /**
   * 清除所有缓存
   */
  clear(): void {
    // 取消所有待处理的请求
    for (const controller of this.abortControllers.values()) {
      controller.abort();
    }
    this.cache.clear();
    this.pendingRequests.clear();
    this.abortControllers.clear();
  }

  /**
   * 获取缓存统计信息（用于调试）
   */
  getStats(): { size: number; pending: number } {
    return {
      size: this.cache.size,
      pending: this.pendingRequests.size,
    };
  }
}

// 单例导出
export const nodeDetailCache = new NodeDetailCacheService();
