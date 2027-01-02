<template>
  <a-layout class="app-shell">
    <!-- Collapsible Arco Sider -->
    <a-layout-sider
      class="app-sider"
      :collapsed="collapsed"
      :width="224"
      :collapsed-width="56"
      hide-trigger
      collapsible
    >
      <div class="brand-bar">
        <div class="brand-mark" aria-hidden="true">
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none">
            <path
              d="M3.5 9.5C6.3 6 9.7 6 12 9.5C14.3 13 17.7 13 20.5 9.5"
              stroke="#FFFFFF"
              stroke-width="2.2"
              stroke-linecap="round"
            />
            <path
              d="M3.5 15.2C6.3 11.7 9.7 11.7 12 15.2C14.3 18.7 17.7 18.7 20.5 15.2"
              stroke="#BEDAFF"
              stroke-width="2"
              stroke-linecap="round"
            />
          </svg>
        </div>
        <div v-show="!collapsed" class="brand-title-wrap">
          <span class="brand-name">流韵</span>
          <span class="brand-sub">RimeFlow</span>
        </div>
      </div>

      <a-scrollbar style="height: calc(100vh - 56px); overflow: auto">
        <a-menu
          :selected-keys="[page]"
          :default-open-keys="['grp-memory', 'grp-engine']"
          :collapsed="collapsed"
          auto-open-selected
          @menu-item-click="onSelectMenu"
        >
          <a-menu-item key="sandbox">
            <template #icon><icon-apps /></template>
            输入测试
          </a-menu-item>

          <a-menu-item key="feedback">
            <template #icon><icon-check-circle /></template>
            <span style="display: inline-flex; align-items: center; gap: 8px">
              <span>上屏记录</span>
              <a-badge v-if="pendingAcCount > 0" :count="pendingAcCount" />
            </span>
          </a-menu-item>

          <a-menu-item key="staging">
            <template #icon><icon-file /></template>
            <span style="display: inline-flex; align-items: center; gap: 8px">
              <span>待整理句子</span>
              <a-badge v-if="pendingStgCount > 0" :count="pendingStgCount" :dot-style="{ background: '#FF7D00' }" />
            </span>
          </a-menu-item>

          <a-menu-item key="graph">
            <template #icon><icon-mind-mapping /></template>
            关联图谱
          </a-menu-item>

          <a-sub-menu key="grp-memory">
            <template #icon><icon-book /></template>
            <template #title>规则与词库</template>
            <a-menu-item key="l2">
              <span style="display: inline-flex; align-items: center; gap: 8px">
                <span>二码单字</span>
                <a-badge v-if="pendingL2Count > 0" :count="pendingL2Count" />
              </span>
            </a-menu-item>
            <a-menu-item key="l4">四码词库</a-menu-item>
            <a-menu-item key="l68">三四字词</a-menu-item>
            <a-menu-item key="typos">屏蔽与纠错</a-menu-item>
          </a-sub-menu>

          <a-sub-menu key="grp-engine">
            <template #icon><icon-settings /></template>
            <template #title>设置与维护</template>
            <a-menu-item key="models">模型配置</a-menu-item>
            <a-menu-item key="strategy">上屏策略</a-menu-item>
            <a-menu-item key="reports">分析报告</a-menu-item>
            <a-menu-item key="deploy">维护与部署</a-menu-item>
          </a-sub-menu>
        </a-menu>
      </a-scrollbar>
    </a-layout-sider>

    <!-- Main Right Layout -->
    <a-layout style="height: 100vh; overflow: hidden; background: #f2f3f5">
      <a-layout-header class="app-header">
        <button class="collapse-trigger" title="收起/展开侧边栏" @click="collapsed = !collapsed">
          <icon-right v-if="collapsed" :size="14" />
          <icon-left v-else :size="14" />
        </button>

        <a-space size="small">
          <a-tag :color="localStatus.reachable && localStatus.has_model ? 'green' : 'orangered'">
            <template #icon><icon-bulb /></template>
            <template v-if="localStatus.reachable && localStatus.has_model">
              {{ localStatus.model }}
              <template v-if="localStatus.loaded">
                · {{ computeLabel }}
              </template>
            </template>
            <template v-else>图谱模式</template>
          </a-tag>

          <a-tag :color="sysStatus.cloud_configured ? 'arcoblue' : 'gray'">
            <template #icon><icon-cloud /></template>
            {{ sysStatus.cloud_configured ? sysStatus.cloud_model : "云端未配置" }}
          </a-tag>

          <a-tag :color="sysStatus.rime_deployed ? 'green' : 'orangered'">
            {{ sysStatus.preview ? "2.1 开发预览 · 独立数据" : sysStatus.rime_deployed ? "已检测到 Rime 配置" : "Rime 待部署" }}
          </a-tag>
        </a-space>
      </a-layout-header>

      <a-layout-content class="app-content">
        <a-breadcrumb class="breadcrumb-bar">
          <a-breadcrumb-item>主页</a-breadcrumb-item>
          <a-breadcrumb-item v-for="(c, i) in currentCrumbs" :key="i">{{ c }}</a-breadcrumb-item>
        </a-breadcrumb>

        <!-- ==================== PAGE 1: SANDBOX ==================== -->
        <div v-show="page === 'sandbox'" class="page-panel">
          <div class="kpi-grid">
            <a-card :bordered="true" :body-style="{ padding: '14px 16px' }">
              <a-statistic
                title="打字速度"
                :value="avgCpmNum"
                :precision="1"
                placeholder="--"
                :value-style="{ fontWeight: 700 }"
              >
                <template v-if="avgCpmNum !== undefined" #suffix>
                  <span class="kpi-unit">字/分</span>
                </template>
              </a-statistic>
              <div class="kpi-sub" :title="speedTooltip">{{ speedSub }}</div>
            </a-card>

            <a-card :bordered="true" :body-style="{ padding: '14px 16px' }">
              <a-statistic
                title="首选上屏占比"
                :value="accuracyNum"
                :precision="1"
                placeholder="--"
                :value-style="{ fontWeight: 700 }"
              >
                <template v-if="accuracyNum !== undefined" #suffix>%</template>
              </a-statistic>
              <div class="kpi-sub" :title="accuracySub">{{ accuracySub }}</div>
            </a-card>

            <a-card :bordered="true" :body-style="{ padding: '14px 16px' }">
              <a-statistic title="预计节省按键" :value="totalSavedKeys" :value-style="{ fontWeight: 700 }" />
              <div class="kpi-sub" :title="savedKeysTooltip">{{ savedKeysSub }}</div>
            </a-card>

            <a-card :bordered="true" :body-style="{ padding: '14px 16px' }">
              <a-statistic
                title="快捷选词"
                :value="metrics.no_number_selects || 0"
                :value-style="{ fontWeight: 700 }"
              />
              <div class="kpi-sub">非数字键选词次数</div>
            </a-card>

            <a-card :bordered="true" :body-style="{ padding: '14px 16px' }">
              <a-statistic
                title="词语关联数"
                :value="graphData.edge_count || 0"
                :value-style="{ fontWeight: 700 }"
              />
              <div class="kpi-sub" :title="graphSub">{{ graphSub }}</div>
            </a-card>
          </div>

          <a-card class="full-card" :title="sandbox.isolated ? '独立输入模拟器' : '输入模拟器'">
            <template #extra>
              <a-space size="small">
                <a-button @click="rhythmVisible = true">输入统计</a-button>
                <a-select
                  :model-value="sandbox.sentence?.scene || 'general'"
                  style="width: 110px"
                  @change="setScene"
                >
                  <a-option value="general">通用</a-option>
                  <a-option value="chat">聊天</a-option>
                  <a-option value="code">代码</a-option>
                  <a-option value="writing">写作</a-option>
                </a-select>
                <a-button @click="mouseSend">
                  <template #icon><icon-send /></template>
                  模拟发送
                </a-button>
                <a-button @click="sbReset">清空</a-button>
              </a-space>
            </template>

            <a-space wrap class="toolbar-row">
              <a-button @click="playSeq('jntmdetmqihfhk ')">全码连打</a-button>
              <a-button @click="playSeq('jntmd tmqihfhk ')">一码手选</a-button>
              <a-button @click="playSeq('tshwsijx')">童话世界</a-button>
              <a-button @click="playSeq('tshwsijm')">通话时间</a-button>
              <a-button @click="playSeq('wzsfme')">三字词</a-button>
              <a-button @click="playSeq('sijm')">同音选词</a-button>
              <a-button @click="playSeq([...'sijm', 'Tab'])">翻页测试</a-button>
            </a-space>

            <div
              ref="sbBoxRef"
              class="sandbox-box"
              tabindex="0"
              role="textbox"
              aria-label="自然码输入模拟器"
              aria-describedby="sandbox-keys"
              @keydown="onSandboxKeydown"
            >
              <span>{{ sandbox.committed_text || "" }}</span>
              <span v-if="sandbox.composing" class="sb-composing">{{ sandbox.composing }}</span>
              <span v-if="sandbox.pending_keys" class="code-pill" title="选词后接回的按键">{{ sandbox.pending_keys }}</span>
              <span class="sb-caret" />
            </div>

            <div class="cand-strip">
              <template v-if="!sandbox.composing">
                <span style="color: #86909c">切到英文键盘，在上方试打自然码。{{ sandbox.isolated ? "此处使用示例词表，不写入个人学习记录。" : "" }}</span>
              </template>
              <template v-else-if="!sandbox.candidates?.length">
                <span class="code-pill">{{ sandbox.composing }}</span>
              </template>
              <template v-else>
                <span
                  v-for="(c, i) in sandbox.candidates"
                  :key="i"
                  class="cand-chip"
                  :class="{ active: i === 0 }"
                >
                  <span class="cand-lbl">{{ c.label }}</span>
                  <span>{{ c.text }}</span>
                  <span v-if="c.comment" style="font-size: 12px; color: #86909c">{{ c.comment }}</span>
                </span>
                <span
                  v-if="sandbox.total_pages > 1"
                  style="margin-left: auto; font-size: 13px; color: #86909c"
                >
                  {{ sandbox.page }}/{{ sandbox.total_pages }} · {{ sandbox.previous_page_key }} 上一页 · {{ sandbox.next_page_key }} 下一页
                </span>
              </template>
            </div>

            <div id="sandbox-keys" class="sb-meta-bar">
              <span>空格选首项 · 偶数码后 u / i 选二、三项 · Tab 下一页 · v 上一页</span>
              <span style="color: #86909c">首页奇数码后 u / i / v 继续拼写</span>
            </div>
            <a-alert v-if="sandbox.pending_keys" type="info" :show-icon="false">
              请选择当前候选，再接回暂存的按键。退格先删除暂存键。
            </a-alert>

            <div class="sb-meta-bar">
              <span>
                <span style="color: #86909c">当前句：</span>
                <strong>{{ sandbox.sentence?.text || "—" }}</strong>
              </span>
              <span style="color: #86909c">{{ sandbox.last_action || "就绪" }}{{ sysStatus.preview && localStatus.mode === "gguf" ? (localStatus.error ? " · 整词模型未加载" : localStatus.loaded ? (state.settings?.local_ai_enabled ? " · 整词模型已就绪" : " · 整词预测已关闭") : " · 正在加载整词模型") : "" }}</span>
            </div>

            <div class="sb-meta-bar">
              <a-space wrap size="mini">
                <span style="color: #86909c">下一步预测：</span>
                <template v-if="sandbox.live_predictions?.items?.length">
                  <a-tag
                    v-for="(it, idx) in sandbox.live_predictions.items"
                    :key="idx"
                    :color="it.level === 'L2' ? 'arcoblue' : 'gray'"
                  >
                    <strong>{{ it.word }}</strong>
                    <span style="font-family: var(--arc-mono); margin: 0 4px">{{ it.code }}</span>
                    {{ Math.round(it.confidence * 100) }}%
                  </a-tag>
                </template>
                <span v-else style="color: #86909c">—</span>
              </a-space>
              <span v-if="sandbox.live_predictions?.items?.length" style="font-size: 13px; color: #86909c">
                {{ sandbox.live_predictions.provider }} · 图谱 {{ sandbox.live_predictions.graph_ms ?? 0 }}ms
                <template v-if="sandbox.live_predictions.llm_ms">
                  · LLM {{ sandbox.live_predictions.llm_ms }}ms
                </template>
              </span>
            </div>
          </a-card>
        </div>

        <!-- ==================== PAGE 2: FEEDBACK ==================== -->
        <div v-show="page === 'feedback'" class="page-panel">
          <a-card class="full-card" title="历史上屏反馈">
            <template #extra>
              <a-space>
                <a-select v-model="fbLevel" style="width: 124px" @change="refresh">
                  <a-option value="">全部类型</a-option>
                  <a-option value="L2">二码单字</a-option>
                  <a-option value="L4">四码词条</a-option>
                  <a-option value="L6">三字词</a-option>
                  <a-option value="L8">四字词</a-option>
                </a-select>
                <a-select v-model="fbVerdict" style="width: 128px" @change="refresh">
                  <a-option value="">全部状态</a-option>
                  <a-option value="pending">待确认</a-option>
                  <a-option value="approved">已确认</a-option>
                  <a-option value="edited">退格修改</a-option>
                  <a-option value="rejected">已纠正</a-option>
                  <a-option value="blacklisted">已屏蔽</a-option>
                </a-select>
              </a-space>
            </template>

            <div class="table-fill">
              <a-table
                :data="autoCommits"
                :bordered="false"
                :pagination="tablePagination"
                :scroll="{ y: '100%' }"
                :scrollbar="true"
                row-key="event_id"
                size="medium"
              >
                <template #columns>
                  <a-table-column title="层级" :width="68">
                    <template #cell="{ record }">
                      <a-tag class="tag-sm" :color="record.level === 'L2' ? 'arcoblue' : 'gray'">
                        {{ record.level }}
                      </a-tag>
                    </template>
                  </a-table-column>
                  <a-table-column title="所在句" :width="192" ellipsis tooltip>
                    <template #cell="{ record }">
                      {{ record.sentence_before || record.context_before || "—" }}
                    </template>
                  </a-table-column>
                  <a-table-column title="编码" :width="104">
                    <template #cell="{ record }">
                      <span class="code-pill">{{ record.trigger_code }}</span>
                    </template>
                  </a-table-column>
                  <a-table-column title="上屏词" :width="116" ellipsis tooltip>
                    <template #cell="{ record }">
                      <strong>{{ record.committed }}</strong>
                      <span v-if="record.corrected_to" style="color: #86909c"> → {{ record.corrected_to }}</span>
                    </template>
                  </a-table-column>
                  <a-table-column title="来源" :width="96" ellipsis tooltip>
                    <template #cell="{ record }">
                      <span style="color: #4e5969; white-space: nowrap">{{ reasonLabel(record.reason) }}</span>
                    </template>
                  </a-table-column>
                  <a-table-column title="状态" :width="96">
                    <template #cell="{ record }">
                      <a-tag class="status-tag" :color="verdictColor(record.verdict)">
                        {{ verdictLabel(record.verdict) }}
                      </a-tag>
                    </template>
                  </a-table-column>
                  <a-table-column title="操作" :width="206">
                    <template #cell="{ record }">
                      <div class="fb-actions">
                        <a-button
                          class="fb-btn"
                          size="mini"
                          status="success"
                          @click="sendFb(record.event_id, 'approved', '')"
                        >
                          确认
                        </a-button>
                        <a-dropdown v-if="altCandidates(record).length" trigger="click">
                          <a-button class="fb-btn-mid" size="mini" status="danger">
                            纠正<icon-down :size="12" style="margin-left: 2px" />
                          </a-button>
                          <template #content>
                            <a-doption
                              v-for="w in altCandidates(record)"
                              :key="w"
                              @click="sendFb(record.event_id, 'rejected', w)"
                            >
                              改为「{{ w }}」
                            </a-doption>
                            <a-doption @click="sendFb(record.event_id, 'rejected', '')">仅标记误触</a-doption>
                          </template>
                        </a-dropdown>
                        <a-button
                          v-else
                          class="fb-btn-mid"
                          size="mini"
                          status="danger"
                          @click="sendFb(record.event_id, 'rejected', '')"
                        >
                          纠正
                        </a-button>
                        <a-button class="fb-btn" size="mini" @click="sendFb(record.event_id, 'blacklisted', '')">
                          屏蔽
                        </a-button>
                      </div>
                    </template>
                  </a-table-column>
                </template>
              </a-table>
            </div>
          </a-card>
        </div>

        <!-- ==================== PAGE 3: STAGING SENTENCES ==================== -->
        <div v-show="page === 'staging'" class="page-panel">
          <a-card class="full-card">
            <template #title>
              <a-space>
                <span>待整理句子</span>
                <a-tag color="orangered">待整理 {{ pendingStgCount }}</a-tag>
              </a-space>
            </template>
            <template #extra>
              <a-space>
                <a-popconfirm content="确认清空所有待整理句子？" @ok="clearStaging">
                  <a-button>清空列表</a-button>
                </a-popconfirm>
                <a-button type="primary" :loading="analyzing" @click="runCloudAnalysis">
                  整理并入库
                </a-button>
              </a-space>
            </template>

            <div class="table-fill">
              <a-table
                :data="stagingRows"
                :bordered="false"
                :pagination="tablePagination"
                :scroll="{ y: '100%' }"
                :scrollbar="true"
                row-key="id"
                size="medium"
              >
                <template #columns>
                  <a-table-column title="状态" :width="104">
                    <template #cell="{ record }">
                      <a-tag
                        class="tag-md"
                        :color="
                          record.status === 'pending' ? 'orangered' : record.status === 'cleaned' ? 'green' : 'gray'
                        "
                      >
                        {{
                          record.status === "pending" ? "待整理" : record.status === "cleaned" ? "已入库" : "已忽略"
                        }}
                      </a-tag>
                    </template>
                  </a-table-column>
                  <a-table-column title="场景" :width="84">
                    <template #cell="{ record }">
                      <a-tag class="tag-sm">{{ sceneLabel(record.scene) }}</a-tag>
                    </template>
                  </a-table-column>
                  <a-table-column title="句子内容" data-index="text" ellipsis tooltip />
                  <a-table-column title="断句方式" :width="104">
                    <template #cell="{ record }">
                      <span style="white-space: nowrap">{{ endReasonLabel(record.end_reason) }}</span>
                    </template>
                  </a-table-column>
                  <a-table-column title="说明" :width="160" ellipsis tooltip>
                    <template #cell="{ record }">
                      <span style="color: #86909c">{{ record.note || "—" }}</span>
                    </template>
                  </a-table-column>
                  <a-table-column title="操作" :width="88">
                    <template #cell="{ record }">
                      <a-button
                        v-if="record.status === 'pending'"
                        class="tbl-btn"
                        size="mini"
                        status="danger"
                        @click="discardStg(record.id)"
                      >
                        忽略
                      </a-button>
                      <span v-else style="color: #c9cdd4">—</span>
                    </template>
                  </a-table-column>
                </template>
              </a-table>
            </div>
          </a-card>
        </div>

        <!-- ==================== PAGE 4: GRAPH ==================== -->
        <div v-show="page === 'graph'" class="page-panel">
          <a-card class="full-card">
            <template #title>
              <a-space>
                <span>个人关联图谱</span>
                <a-radio-group v-model="graphView" type="button" @change="refresh">
                  <a-radio value="topic">常用词关联 ({{ graphData.topic_edge_count || 0 }})</a-radio>
                  <a-radio value="seq">上下文连词 ({{ graphData.seq_edge_count || 0 }})</a-radio>
                  <a-radio value="all">全部</a-radio>
                </a-radio-group>
              </a-space>
            </template>

            <a-space class="toolbar-row" wrap>
              <a-input
                v-model="graphQuery"
                placeholder="搜索词语"
                allow-clear
                style="width: 160px"
                @input="refresh"
                @clear="refresh"
              />
              <a-input v-model="newEdge.src" placeholder="前词" style="width: 120px" />
              <a-input v-model="newEdge.dst" placeholder="关联词" style="width: 120px" />
              <a-select v-model="newEdge.edge_type" style="width: 132px">
                <a-option value="topic">主题关联</a-option>
                <a-option value="seq">上下文连词</a-option>
                <a-option value="scene">场景关联</a-option>
              </a-select>
              <a-button type="primary" @click="addEdge">添加关联</a-button>
            </a-space>

            <a-tabs v-model:active-key="graphTab" :animation="false" class="fill-tabs">
              <a-tab-pane key="viz" title="关系图">
                <div class="graph-canvas-wrap">
                  <svg class="graph-canvas" viewBox="0 0 960 400" preserveAspectRatio="xMidYMid meet">
                    <text
                      v-if="!graphViz.nodes.length"
                      x="480"
                      y="204"
                      text-anchor="middle"
                      fill="#86909C"
                      font-size="14"
                    >
                      暂无图谱数据
                    </text>
                    <g v-else>
                      <line
                        v-for="(e, idx) in graphViz.edges"
                        :key="'e-' + idx"
                        :x1="e.x1"
                        :y1="e.y1"
                        :x2="e.x2"
                        :y2="e.y2"
                        :stroke="e.color"
                        stroke-opacity="0.55"
                        :stroke-width="e.sw"
                      />
                      <g
                        v-for="n in graphViz.nodes"
                        :key="'n-' + n.id"
                        :transform="`translate(${n.x.toFixed(1)},${n.y.toFixed(1)})`"
                      >
                        <rect
                          :x="(-n.rw / 2).toFixed(1)"
                          y="-14"
                          :width="n.rw"
                          height="28"
                          rx="14"
                          :fill="n.isScene ? '#E8FFEA' : '#FFFFFF'"
                          :stroke="n.isScene ? '#00B42A' : '#165DFF'"
                          stroke-width="1.2"
                        />
                        <text
                          y="4.5"
                          text-anchor="middle"
                          font-size="13"
                          fill="#1D2129"
                          font-family="MiSans, sans-serif"
                        >
                          {{ n.label }}
                        </text>
                      </g>
                    </g>
                  </svg>
                </div>
              </a-tab-pane>

              <a-tab-pane key="edges" :title="`关联列表 (${(graphData.edges || []).length})`">
                <div class="table-fill">
                  <a-table
                    :data="graphData.edges || []"
                    :bordered="false"
                    :pagination="tablePagination"
                    :scroll="{ y: '100%' }"
                    :scrollbar="true"
                    size="medium"
                  >
                    <template #columns>
                      <a-table-column title="前词">
                        <template #cell="{ record }"><strong>{{ record.src }}</strong></template>
                      </a-table-column>
                      <a-table-column title="关联词">
                        <template #cell="{ record }"><strong>{{ record.dst }}</strong></template>
                      </a-table-column>
                      <a-table-column title="关系" :width="116">
                        <template #cell="{ record }">
                          <a-tag
                            class="tag-lg"
                            :color="
                              record.edge_type === 'seq'
                                ? 'arcoblue'
                                : record.edge_type === 'scene'
                                  ? 'green'
                                  : 'gray'
                            "
                          >
                            {{
                              record.edge_type === "seq"
                                ? "上下文连词"
                                : record.edge_type === "scene"
                                  ? "场景关联"
                                  : "主题关联"
                            }}
                          </a-tag>
                        </template>
                      </a-table-column>
                      <a-table-column title="权重" data-index="weight" :width="90" />
                      <a-table-column title="操作" :width="88">
                        <template #cell="{ record }">
                          <a-button
                            class="tbl-btn"
                            size="mini"
                            status="danger"
                            @click="delEdge(record.src, record.dst, record.edge_type)"
                          >
                            移除
                          </a-button>
                        </template>
                      </a-table-column>
                    </template>
                  </a-table>
                </div>
              </a-tab-pane>

              <a-tab-pane key="sentences" :title="`已学习句子 (${sentences.length})`">
                <div class="table-fill">
                  <a-table
                    :data="sentences"
                    :bordered="false"
                    :pagination="tablePagination"
                    :scroll="{ y: '100%' }"
                    :scrollbar="true"
                    row-key="id"
                    size="medium"
                  >
                    <template #columns>
                      <a-table-column title="场景" :width="84">
                        <template #cell="{ record }">
                          <a-tag class="tag-sm">{{ sceneLabel(record.scene) }}</a-tag>
                        </template>
                      </a-table-column>
                      <a-table-column title="完整句子" data-index="text" ellipsis tooltip />
                      <a-table-column title="来源" :width="108">
                        <template #cell="{ record }">
                          <a-tag class="tag-md" color="green">{{ sentenceSourceLabel(record.source) }}</a-tag>
                        </template>
                      </a-table-column>
                    </template>
                  </a-table>
                </div>
              </a-tab-pane>
            </a-tabs>
          </a-card>
        </div>

        <!-- ==================== PAGE 5: L2 RULES ==================== -->
        <div v-show="page === 'l2'" class="page-panel">
          <a-card class="full-card" title="二码单字与单字顶功">
            <a-tabs v-model:active-key="l2Tab" :animation="false" class="fill-tabs">
              <a-tab-pane key="context" :title="`上下文尾单字 (${l2Rules.length})`">
                <a-space class="toolbar-row" wrap>
                  <a-input v-model="newL2.prev_word" placeholder="上文词（如 输入）" style="width: 156px" />
                  <a-input v-model="newL2.word" placeholder="单字（如 法）" style="width: 128px" />
                  <a-input v-model="newL2.trigger_code" placeholder="二码（留空自动生成）" style="width: 170px" />
                  <a-button type="primary" @click="addL2">添加</a-button>
                </a-space>

                <div class="table-fill">
                  <a-table
                    :data="l2Rules"
                    :bordered="false"
                    :pagination="tablePagination"
                    :scroll="{ y: '100%' }"
                    :scrollbar="true"
                    row-key="rule_key"
                    size="medium"
                  >
                    <template #columns>
                      <a-table-column title="上文词">
                        <template #cell="{ record }"><strong>{{ record.prev_word }}</strong></template>
                      </a-table-column>
                      <a-table-column title="二码" :width="104">
                        <template #cell="{ record }">
                          <span class="code-pill">{{ record.trigger_code }}</span>
                        </template>
                      </a-table-column>
                      <a-table-column title="单字" :width="96">
                        <template #cell="{ record }"><strong>{{ record.word }}</strong></template>
                      </a-table-column>
                      <a-table-column title="状态" :width="104">
                        <template #cell="{ record }">
                          <a-tag
                            class="tag-md"
                            :color="
                              record.status === 'active' ? 'green' : record.status === 'pending' ? 'orangered' : 'gray'
                            "
                          >
                            {{ record.status === "active" ? "生效" : record.status === "pending" ? "待确认" : "已暂停" }}
                          </a-tag>
                        </template>
                      </a-table-column>
                      <a-table-column title="来源" :width="120">
                        <template #cell="{ record }">
                          <span style="color: #4e5969; white-space: nowrap">{{ sourceLabel(record.source) }}</span>
                        </template>
                      </a-table-column>
                      <a-table-column title="操作" :width="148">
                        <template #cell="{ record }">
                          <div class="fb-actions">
                            <a-button
                              v-if="record.status !== 'active'"
                              class="tbl-btn"
                              size="mini"
                              status="success"
                              @click="setL2Status(record.rule_key, 'active')"
                            >
                              启用
                            </a-button>
                            <a-button
                              v-else
                              class="tbl-btn"
                              size="mini"
                              @click="setL2Status(record.rule_key, 'downgraded')"
                            >
                              暂停
                            </a-button>
                            <a-button class="tbl-btn" size="mini" status="danger" @click="delL2(record.rule_key)">
                              删除
                            </a-button>
                          </div>
                        </template>
                      </a-table-column>
                    </template>
                  </a-table>
                </div>
              </a-tab-pane>

              <a-tab-pane key="single_push" :title="`单字顶功 (${singlePushOverview.length})`">
                <a-space class="toolbar-row" wrap>
                  <a-input v-model="newSinglePush.word" placeholder="单字（如 了）" style="width: 120px" />
                  <a-input v-model="newSinglePush.code" placeholder="二码（留空自动生成）" style="width: 168px" />
                  <a-select v-model="newSinglePush.mode" style="width: 112px">
                    <a-option value="allow">允许顶功</a-option>
                    <a-option value="block">禁止顶功</a-option>
                  </a-select>
                  <a-button type="primary" @click="addSinglePush">保存</a-button>
                </a-space>

                <div class="table-fill">
                  <a-table
                    :data="singlePushOverview"
                    :bordered="false"
                    :pagination="tablePagination"
                    :scroll="{ y: '100%' }"
                    :scrollbar="true"
                    row-key="code"
                    size="medium"
                  >
                    <template #columns>
                      <a-table-column title="二码" :width="92">
                        <template #cell="{ record }">
                          <span class="code-pill">{{ record.code }}</span>
                        </template>
                      </a-table-column>
                      <a-table-column title="单字" :width="84">
                        <template #cell="{ record }"><strong>{{ record.word || "—" }}</strong></template>
                      </a-table-column>
                      <a-table-column title="单字率" :width="96">
                        <template #cell="{ record }">
                          {{ Math.round((record.ratio || 0) * 100) }}%
                        </template>
                      </a-table-column>
                      <a-table-column title="单字 / 组词" :width="110">
                        <template #cell="{ record }">
                          {{ record.commits }} / {{ record.word_collisions }}
                        </template>
                      </a-table-column>
                      <a-table-column title="碰撞保护前缀">
                        <template #cell="{ record }">
                          <a-space v-if="record.exemptions?.length" size="mini" wrap>
                            <span v-for="p in record.exemptions" :key="p" class="code-pill">{{ p }}</span>
                          </a-space>
                          <span v-else style="color: #86909c">无冲突</span>
                        </template>
                      </a-table-column>
                      <a-table-column title="状态" :width="96">
                        <template #cell="{ record }">
                          <a-tag class="tag-md" :color="record.active ? 'green' : 'gray'">
                            {{ record.active ? "可参与" : "已屏蔽" }}
                          </a-tag>
                        </template>
                      </a-table-column>
                      <a-table-column title="操作" :width="148">
                        <template #cell="{ record }">
                          <div class="fb-actions">
                            <a-button
                              v-if="record.active"
                              class="tbl-btn"
                              size="mini"
                              @click="toggleSinglePush(record, 'block')"
                            >
                              屏蔽
                            </a-button>
                            <a-button
                              v-else
                              class="tbl-btn"
                              size="mini"
                              status="success"
                              @click="toggleSinglePush(record, 'allow')"
                            >
                              启用
                            </a-button>
                            <a-button
                              v-if="record.mode !== 'auto'"
                              class="tbl-btn"
                              size="mini"
                              status="danger"
                              @click="delSinglePush(record.code)"
                            >
                              还原
                            </a-button>
                          </div>
                        </template>
                      </a-table-column>
                    </template>
                  </a-table>
                </div>
              </a-tab-pane>

              <a-tab-pane
                key="pseudo_split"
                :title="`拆词记录与前缀保护 (${pseudoSplits.length + singlePushExemptions.length})`"
              >
                <div class="grid-2-fill">
                  <div class="page-panel">
                    <a-space class="toolbar-row" wrap>
                      <a-input v-model="newPseudoSplit.code4" placeholder="误组四码（如 zoyi）" style="width: 152px" />
                      <a-input v-model="newPseudoSplit.head_word" placeholder="拆出首字（如 做）" style="width: 140px" />
                      <a-button type="primary" @click="addPseudoSplit">添加拆解</a-button>
                    </a-space>
                    <div class="table-fill">
                      <a-table
                        :data="pseudoSplits"
                        :bordered="false"
                        :pagination="tablePagination"
                        :scroll="{ y: '100%' }"
                        :scrollbar="true"
                        row-key="code4"
                        size="medium"
                      >
                        <template #columns>
                          <a-table-column title="误组四码" :width="104">
                            <template #cell="{ record }">
                              <span class="code-pill">{{ record.code4 }}</span>
                            </template>
                          </a-table-column>
                          <a-table-column title="拆出首字" :width="96">
                            <template #cell="{ record }"><strong>{{ record.head_word }}</strong></template>
                          </a-table-column>
                          <a-table-column title="次数" data-index="hits" :width="72" />
                          <a-table-column title="来源">
                            <template #cell="{ record }">{{ sourceLabel(record.source) }}</template>
                          </a-table-column>
                          <a-table-column title="操作" :width="80">
                            <template #cell="{ record }">
                              <a-button class="tbl-btn" size="mini" status="danger" @click="delPseudoSplit(record.code4)">
                                删除
                              </a-button>
                            </template>
                          </a-table-column>
                        </template>
                      </a-table>
                    </div>
                  </div>

                  <div class="page-panel">
                    <a-space class="toolbar-row" wrap>
                      <a-input v-model="newExemptionPrefix" placeholder="保护三码前缀（如 ley）" style="width: 176px" />
                      <a-button type="primary" @click="addExemption">添加保护</a-button>
                    </a-space>
                    <div class="table-fill">
                      <a-table
                        :data="singlePushExemptions"
                        :bordered="false"
                        :pagination="tablePagination"
                        :scroll="{ y: '100%' }"
                        :scrollbar="true"
                        row-key="prefix3"
                        size="medium"
                      >
                        <template #columns>
                          <a-table-column title="保护前缀" :width="104">
                            <template #cell="{ record }">
                              <span class="code-pill">{{ record.prefix3 }}</span>
                            </template>
                          </a-table-column>
                          <a-table-column title="触发次数" data-index="hits" :width="92" />
                          <a-table-column title="来源">
                            <template #cell="{ record }">{{ sourceLabel(record.source) }}</template>
                          </a-table-column>
                          <a-table-column title="操作" :width="80">
                            <template #cell="{ record }">
                              <a-button
                                class="tbl-btn"
                                size="mini"
                                status="danger"
                                @click="delExemption(record.prefix3)"
                              >
                                删除
                              </a-button>
                            </template>
                          </a-table-column>
                        </template>
                      </a-table>
                    </div>
                  </div>
                </div>
              </a-tab-pane>
            </a-tabs>
          </a-card>
        </div>

        <!-- ==================== PAGE 6: L4 RULES ==================== -->
        <div v-show="page === 'l4'" class="page-panel">
          <a-card class="full-card" title="四码词条与常用词">
            <a-space class="toolbar-row" wrap>
              <a-input v-model="newL4.word" placeholder="词条或置顶单字" style="width: 168px" />
              <a-input v-model="newL4.code" placeholder="编码（留空自动生成）" style="width: 176px" />
              <a-select v-model="newL4.mode" style="width: 136px">
                <a-option value="whitelist">常用词条</a-option>
                <a-option value="domain">专业词汇</a-option>
                <a-option value="pin">首选置顶</a-option>
              </a-select>
              <a-button type="primary" @click="addL4">保存</a-button>
            </a-space>

            <div class="table-fill">
              <a-table
                :data="l4VisibleRules"
                :bordered="false"
                :pagination="tablePagination"
                :scroll="{ y: '100%' }"
                :scrollbar="true"
                row-key="code"
                size="medium"
              >
                <template #columns>
                  <a-table-column title="编码" :width="112">
                    <template #cell="{ record }">
                      <span class="code-pill">{{ record.code }}</span>
                    </template>
                  </a-table-column>
                  <a-table-column title="类型" :width="108">
                    <template #cell="{ record }">
                      <a-tag
                        class="tag-md"
                        :color="
                          record.mode === 'whitelist' ? 'green' : record.mode === 'domain' ? 'arcoblue' : 'orangered'
                        "
                      >
                        {{
                          record.mode === "whitelist" ? "常用词条" : record.mode === "domain" ? "专业词汇" : "首选置顶"
                        }}
                      </a-tag>
                    </template>
                  </a-table-column>
                  <a-table-column title="词条">
                    <template #cell="{ record }"><strong>{{ record.word }}</strong></template>
                  </a-table-column>
                  <a-table-column title="置信度" :width="96">
                    <template #cell="{ record }">{{ Number(record.confidence || 0).toFixed(2) }}</template>
                  </a-table-column>
                  <a-table-column title="来源" :width="120">
                    <template #cell="{ record }">
                      <span style="color: #4e5969; white-space: nowrap">{{ sourceLabel(record.source) }}</span>
                    </template>
                  </a-table-column>
                  <a-table-column title="操作" :width="88">
                    <template #cell="{ record }">
                      <a-button class="tbl-btn" size="mini" status="danger" @click="delL4(record.code)">删除</a-button>
                    </template>
                  </a-table-column>
                </template>
              </a-table>
            </div>
          </a-card>
        </div>

        <!-- ==================== PAGE 7: L6 / L8 RULES ==================== -->
        <div v-show="page === 'l68'" class="page-panel">
          <a-card class="full-card" title="三字与四字固定词">
            <a-space class="toolbar-row" wrap>
              <a-input v-model="newL68.word" placeholder="不可拆三/四字固定词" style="width: 240px" />
              <a-input v-model="newL68.code" placeholder="六/八码（留空自动生成）" style="width: 180px" />
              <a-button type="primary" @click="addL68">保存</a-button>
            </a-space>

            <div class="table-fill">
              <a-table
                :data="l68Rules"
                :bordered="false"
                :pagination="tablePagination"
                :scroll="{ y: '100%' }"
                :scrollbar="true"
                row-key="code"
                size="medium"
              >
                <template #columns>
                  <a-table-column title="层级" :width="84">
                    <template #cell="{ record }">
                      <a-tag class="tag-sm" color="arcoblue">{{ record.level }}</a-tag>
                    </template>
                  </a-table-column>
                  <a-table-column title="编码" :width="128">
                    <template #cell="{ record }">
                      <span class="code-pill">{{ record.code }}</span>
                    </template>
                  </a-table-column>
                  <a-table-column title="词条">
                    <template #cell="{ record }"><strong>{{ record.word }}</strong></template>
                  </a-table-column>
                  <a-table-column title="来源" :width="120">
                    <template #cell="{ record }">
                      <span style="color: #4e5969; white-space: nowrap">{{ sourceLabel(record.source) }}</span>
                    </template>
                  </a-table-column>
                  <a-table-column title="操作" :width="88">
                    <template #cell="{ record }">
                      <a-button class="tbl-btn" size="mini" status="danger" @click="delL68(record.code)">删除</a-button>
                    </template>
                  </a-table-column>
                </template>
              </a-table>
            </div>
          </a-card>
        </div>

        <!-- ==================== PAGE 8: BLACKLIST & TYPOS ==================== -->
        <div v-show="page === 'typos'" class="page-panel">
          <div class="grid-2-fill">
            <a-card class="full-card" title="屏蔽编码">
              <a-space class="toolbar-row">
                <a-input v-model="newBlCode" placeholder="编码（如 sijm）" style="width: 180px" />
                <a-button status="danger" type="primary" @click="addBlacklist">屏蔽</a-button>
              </a-space>
              <div class="table-fill">
                <a-table
                  :data="blacklistRules"
                  :bordered="false"
                  :pagination="tablePagination"
                  :scroll="{ y: '100%' }"
                  :scrollbar="true"
                  row-key="code"
                  size="medium"
                >
                  <template #columns>
                    <a-table-column title="编码">
                      <template #cell="{ record }">
                        <span class="code-pill">{{ record.code }}</span>
                      </template>
                    </a-table-column>
                    <a-table-column title="来源">
                      <template #cell="{ record }">
                        <span style="color: #4e5969; white-space: nowrap">{{ sourceLabel(record.source) }}</span>
                      </template>
                    </a-table-column>
                    <a-table-column title="操作" :width="84">
                      <template #cell="{ record }">
                        <a-button class="tbl-btn" size="mini" @click="delL4(record.code)">解除</a-button>
                      </template>
                    </a-table-column>
                  </template>
                </a-table>
              </div>
            </a-card>

            <a-card class="full-card" title="误敲纠错">
              <a-tabs v-model:active-key="typoTab" :animation="false" class="fill-tabs">
                <a-tab-pane key="words" :title="`错码映射 (${typos.length})`">
                  <a-space class="toolbar-row" wrap>
                    <a-input v-model="newTypo.wrong_code" placeholder="错码" style="width: 96px" />
                    <a-input v-model="newTypo.correct_code" placeholder="正码" style="width: 96px" />
                    <a-input v-model="newTypo.word" placeholder="目标词" style="width: 108px" />
                    <a-button type="primary" @click="addTypo">添加</a-button>
                  </a-space>
                  <div class="table-fill">
                    <a-table
                      :data="typos"
                      :bordered="false"
                      :pagination="tablePagination"
                      :scroll="{ y: '100%' }"
                      :scrollbar="true"
                      row-key="rule_id"
                      size="medium"
                    >
                      <template #columns>
                        <a-table-column title="错码" :width="92">
                          <template #cell="{ record }">
                            <span class="code-pill">{{ record.wrong_code }}</span>
                          </template>
                        </a-table-column>
                        <a-table-column title="目标词">
                          <template #cell="{ record }"><strong>{{ record.word }}</strong></template>
                        </a-table-column>
                        <a-table-column title="次数" data-index="occurrences" :width="72" />
                        <a-table-column title="正码" :width="100">
                          <template #cell="{ record }">
                            <span class="code-pill">{{ record.correct_code || "—" }}</span>
                          </template>
                        </a-table-column>
                        <a-table-column title="操作" :width="84">
                          <template #cell="{ record }">
                            <a-button class="tbl-btn" size="mini" status="danger" @click="delTypo(record)">
                              删除
                            </a-button>
                          </template>
                        </a-table-column>
                      </template>
                    </a-table>
                  </div>
                </a-tab-pane>

                <a-tab-pane key="keys" :title="`键位习惯 (${keyConfusions.length})`">
                  <div class="table-fill">
                    <a-table
                      :data="keyConfusions"
                      :bordered="false"
                      :pagination="tablePagination"
                      :scroll="{ y: '100%' }"
                      :scrollbar="true"
                      size="medium"
                    >
                      <template #columns>
                        <a-table-column title="位置" :width="92">
                          <template #cell="{ record }">
                            <a-tag class="tag-md" :color="record.pos_role === 'initial' ? 'arcoblue' : 'gray'">
                              {{ record.pos_role === "initial" ? "声母位" : "韵母位" }}
                            </a-tag>
                          </template>
                        </a-table-column>
                        <a-table-column title="键位映射">
                          <template #cell="{ record }">
                            <span class="code-pill">{{ record.wrong_key }}</span>
                            <span style="margin: 0 6px; color: #86909c">→</span>
                            <span class="code-pill">{{ record.right_key }}</span>
                          </template>
                        </a-table-column>
                        <a-table-column title="次数" data-index="hits" :width="72" />
                        <a-table-column title="状态" :width="96">
                          <template #cell="{ record }">
                            <a-tag class="tag-md" :color="record.hits >= 2 ? 'green' : 'orangered'">
                              {{ record.hits >= 2 ? "已生效" : "积累中" }}
                            </a-tag>
                          </template>
                        </a-table-column>
                        <a-table-column title="操作" :width="84">
                          <template #cell="{ record }">
                            <a-button class="tbl-btn" size="mini" status="danger" @click="delKeyConfusion(record)">
                              删除
                            </a-button>
                          </template>
                        </a-table-column>
                      </template>
                    </a-table>
                  </div>
                </a-tab-pane>
              </a-tabs>
            </a-card>
          </div>
        </div>

        <!-- ==================== PAGE 9: MODELS ==================== -->
        <div v-show="page === 'models'" class="page-panel">
          <div class="grid-2">
            <a-card :title="localStatus.mode === 'gguf' ? '本地模型（整词重排）' : '本地模型（Ollama）'">
              <template #extra>
                <a-tag :color="localStatus.reachable && localStatus.has_model ? 'green' : 'orangered'">
                  <template v-if="localStatus.reachable && localStatus.has_model">
                    {{ localStatus.model }}
                    <template v-if="localStatus.loaded">
                      · {{ computeLabel }}
                    </template>
                  </template>
                  <template v-else>离线图谱模式</template>
                </a-tag>
              </template>

              <div class="setting-row">
                <span>启用本地模型预测（关闭后仍可使用图谱）</span>
                <a-switch v-model="form.local_ai_enabled" @change="saveSettings" />
              </div>
              <div class="setting-row">
                <span>仅使用 CPU 运行{{ localStatus.mode === 'gguf' ? '（重启后台生效）' : '' }}</span>
                <a-switch v-model="form.local_ai_cpu_only" @change="saveSettings" />
              </div>

              <div v-if="localStatus.mode === 'gguf'" class="status-note">
                <template v-if="localStatus.restart_needed">已保存设备偏好，重启流韵后台后切换。</template>
                <template v-else-if="localStatus.fallback === 'low_vram'">启动时可用显存不足，本次使用 CPU。</template>
                <template v-else-if="localStatus.fallback">本次未能启动 CUDA，已回退到 CPU。</template>
                <template v-else-if="localStatus.loaded">当前使用 {{ computeLabel }}，推理线程数为 {{ localStatus.threads }}。</template>
                <template v-else>{{ localStatus.error ? "整词模型未加载" : "正在加载整词模型" }}</template>
              </div>
              <template v-else>
              <div class="field-block" style="margin-top: 14px">
                <label class="field-label">服务地址</label>
                <a-input v-model="form.local_ai_url" />
              </div>

              <div class="grid-2" style="gap: 12px">
                <div class="field-block">
                  <label class="field-label">已安装模型</label>
                  <a-select v-model="form.local_ai_model" allow-create>
                    <a-option v-for="m in modelOptions" :key="m.value" :value="m.value">{{ m.label }}</a-option>
                  </a-select>
                </div>
                <div class="field-block">
                  <label class="field-label">上下文 / 显存释放</label>
                  <a-space size="small" style="width: 100%">
                    <a-input-number v-model="form.local_ai_num_ctx" :min="256" :max="1024" :step="128" hide-button />
                    <a-input v-model="form.local_ai_keep_alive" style="width: 78px" />
                  </a-space>
                </div>
              </div>

              <a-space style="margin-top: 4px">
                <a-button type="primary" @click="saveSettings">保存</a-button>
                <a-button :loading="benching" @click="benchLocalAI">测速</a-button>
              </a-space>
              <div v-if="localBenchOut" class="status-note">
                <span :style="{ color: localBenchOut.ok ? '#00B42A' : '#F53F3F' }">
                  {{ localBenchOut.text }}
                </span>
              </div>
              </template>
            </a-card>

            <a-card title="云端模型（OpenAI 兼容）">
              <template #extra>
                <a-tag :color="sysStatus.cloud_configured ? 'arcoblue' : 'gray'">
                  {{ sysStatus.cloud_configured ? sysStatus.cloud_model : "未启用" }}
                </a-tag>
              </template>

              <div class="setting-row">
                <span>启用云端定期分析</span>
                <a-switch v-model="form.cloud_ai_enabled" @change="saveSettings" />
              </div>

              <div class="field-block" style="margin-top: 14px">
                <label class="field-label">Base URL</label>
                <a-input v-model="form.cloud_ai_base_url" placeholder="https://api.deepseek.com/v1" />
              </div>
              <div class="field-block">
                <label class="field-label">API Key</label>
                <a-input-password v-model="form.cloud_ai_api_key" placeholder="sk-..." />
              </div>
              <div class="grid-2" style="gap: 12px">
                <div class="field-block">
                  <label class="field-label">模型名称</label>
                  <a-input v-model="form.cloud_ai_model" />
                </div>
                <div class="field-block">
                  <label class="field-label">每隔几句整理（0 为手动）</label>
                  <a-input-number
                    v-model="form.cloud_auto_interval_sentences"
                    :min="0"
                    :max="200"
                    hide-button
                  />
                </div>
              </div>

              <a-space style="margin-top: 4px">
                <a-button type="primary" @click="saveSettings">保存</a-button>
                <a-button :loading="testingCloud" @click="testCloudAI">测试连接</a-button>
              </a-space>
              <div v-if="cloudTestOut" class="status-note">
                <span :style="{ color: cloudTestOut.ok ? '#00B42A' : '#F53F3F' }">
                  {{ cloudTestOut.text }}
                </span>
              </div>
            </a-card>
          </div>
        </div>

        <!-- ==================== PAGE 10: STRATEGY ==================== -->
        <div v-show="page === 'strategy'" class="page-panel">
          <a-card title="上屏与断句设置">
            <template #extra>
              <a-space>
                <a-button type="primary" @click="saveSettings">保存设置</a-button>
              </a-space>
            </template>

            <div class="strategy-cols">
              <div>
                <div class="setting-row">
                  <span>启用流韵辅助</span>
                  <a-switch v-model="form.enabled" />
                </div>
                <div class="setting-row">
                  <span>动态八码顶功</span>
                  <a-switch v-model="form.auto_push_5th_key" :disabled="!form.enabled" />
                </div>
                <div class="setting-row">
                  <span>语义双拼纠错建议</span>
                  <a-switch v-model="form.semantic_typo_enabled" :disabled="!form.enabled" />
                </div>
                <div class="setting-row">
                  <span>自动启用学到的二码候选规则</span>
                  <a-switch v-model="form.l2_auto_promote" :disabled="!form.enabled" />
                </div>
              </div>

              <div>
                <div class="setting-row">
                  <span title="鼠标点击可能只是移动光标。开启后，点击可能中断当前草稿。">鼠标点击中断草稿</span>
                  <a-switch v-model="form.mouse_click_flush" />
                </div>
                <div class="setting-row">
                  <span>停顿断句时间（秒）</span>
                  <a-input-number
                    v-model="form.sentence_idle_sec"
                    :min="5"
                    :max="120"
                    :step="5"
                    style="width: 108px"
                  />
                </div>
                <div class="setting-row">
                  <span>切屏草稿保留（秒）</span>
                  <a-input-number
                    v-model="form.window_draft_ttl_sec"
                    :min="10"
                    :max="300"
                    :step="10"
                    style="width: 108px"
                  />
                </div>
              </div>
            </div>
            <div class="sb-meta-bar">
              <span>顶功只在继续输入时确认前段，最多看八码。单个字母用空格确认，纠错建议需手选。</span>
            </div>
          </a-card>
        </div>

        <!-- ==================== PAGE 11: REPORTS ==================== -->
        <div v-show="page === 'reports'" class="page-panel">
          <a-card class="full-card" title="习惯分析报告">
            <template #extra>
              <a-space>
                <a-tag>待整理 {{ pendingStgCount }} 句</a-tag>
                <span :title="analysisInterval ? '关闭后由你决定何时整理，日常选词和纠错仍会学习' : '开启后按设置的句数整理，默认每 15 句一次'">
                  {{ analysisInterval ? '每 ' + analysisInterval + ' 句自动整理' : '仅手动整理' }}
                </span>
                <a-switch :model-value="analysisInterval > 0" :loading="changingAnalysis"
                          aria-label="自动整理" @change="toggleAnalysis" />
                <a-button type="primary" :loading="analyzing" @click="runCloudAnalysis">立即整理分析</a-button>
              </a-space>
            </template>
            <div class="table-fill">
              <a-table
                :data="reports"
                :bordered="false"
                :pagination="tablePagination"
                :scroll="{ y: '100%' }"
                :scrollbar="true"
                row-key="id"
                size="medium"
              >
                <template #columns>
                  <a-table-column title="来源" :width="170">
                    <template #cell="{ record }">
                      <a-tag :color="String(record.provider).startsWith('cloud:') ? 'arcoblue' : 'gray'">
                        {{ record.provider }}
                      </a-tag>
                    </template>
                  </a-table-column>
                  <a-table-column title="时间" :width="180">
                    <template #cell="{ record }">
                      {{ new Date((record.created_at || 0) * 1000).toLocaleString() }}
                    </template>
                  </a-table-column>
                  <a-table-column title="本次分析摘要" data-index="summary" />
                </template>
              </a-table>
            </div>
          </a-card>
        </div>

        <!-- ==================== PAGE 12: DEPLOY ==================== -->
        <div v-show="page === 'deploy'" class="page-panel">
          <a-card class="section-card" title="个人输入策略">
            <a-space wrap>
              <a-button :loading="rebuildingPolicy" :disabled="!sysStatus.incremental_policy || sysStatus.preview"
                        @click="rebuildPolicy">重建输入策略</a-button>
              <span v-if="sysStatus.preview" class="status-note">独立预览不修改正式版策略。</span>
              <span v-else-if="!sysStatus.incremental_policy" class="status-note">后台仍在使用旧版，下次启动流韵后启用增量更新。</span>
              <span v-else class="status-note">平时只读变化的词频和规则。偏好未生效时可重建，下一次输入可能稍慢。</span>
            </a-space>
          </a-card>
          <a-card class="section-card" title="数据清理与重置">
            <a-space wrap>
              <a-select v-model="pruneDays" style="width: 152px">
                <a-option :value="30">30 天未用</a-option>
                <a-option :value="60">60 天未用</a-option>
                <a-option :value="90">90 天未用</a-option>
                <a-option :value="180">180 天未用</a-option>
              </a-select>
              <a-button @click="previewPrune">预览范围</a-button>
              <a-popconfirm content="确认清理长期未使用的词条与关联？" @ok="executePrune">
                <a-button status="danger">清理低频数据</a-button>
              </a-popconfirm>
              <a-button type="primary" @click="exportSlimDict">导出精简词库</a-button>
              <a-popconfirm
                content="将清空所有学习到的规则、词频、待整理句子与关联图谱（仅保留模型配置）。确认重置？"
                type="warning"
                @ok="resetAllData"
              >
                <a-button type="primary" status="danger">重置学习数据</a-button>
              </a-popconfirm>
            </a-space>
            <div v-if="pruneResult" class="status-note">{{ pruneResult }}</div>
          </a-card>

          <a-card class="full-card" title="系统部署">
            <div class="table-fill">
              <a-table
                :data="deployRows"
                :bordered="false"
                :pagination="false"
                :scroll="{ y: '100%' }"
                :scrollbar="true"
                size="medium"
              >
                <template #columns>
                  <a-table-column title="模块" data-index="name" :width="210" />
                  <a-table-column title="状态" :width="104">
                    <template #cell="{ record }">
                      <a-tag class="tag-md" :color="record.ok ? 'green' : 'orangered'">{{ record.statusText }}</a-tag>
                    </template>
                  </a-table-column>
                  <a-table-column title="PowerShell 命令（任意目录直接粘贴）">
                    <template #cell="{ record }">
                      <span class="deploy-cmd">{{ record.cmd }}</span>
                    </template>
                  </a-table-column>
                  <a-table-column title="" :width="96">
                    <template #cell="{ record }">
                      <a-button class="tbl-btn-wide" size="mini" @click="copyText(record.cmd)">
                        <template #icon><icon-copy /></template>
                        复制
                      </a-button>
                    </template>
                  </a-table-column>
                </template>
              </a-table>
            </div>
          </a-card>
        </div>
      </a-layout-content>
    </a-layout>
  </a-layout>
  <a-modal v-model:visible="rhythmVisible" title="输入统计" :width="680" :footer="false" :body-style="{ maxHeight: '70vh', overflow: 'auto' }">
    <a-space direction="vertical" fill size="large">
      <a-space>
        <a-radio-group type="button" v-model="rhythmPeriod">
          <a-radio value="today">今天</a-radio>
          <a-radio value="total">升级以来</a-radio>
        </a-radio-group>
        <span class="kpi-sub">已上屏 {{ rhythm.chars || 0 }} 个汉字 · 仅统计正式输入</span>
      </a-space>
      <div style="display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px">
        <a-statistic v-for="item in rhythmRates" :key="item.label" :title="item.label"
          :value="item.value ?? undefined" :precision="item.precision" placeholder="—" />
      </div>
      <a-descriptions :column="2" bordered size="small">
        <a-descriptions-item v-for="item in rhythmCounts" :key="item[0]" :label="item[1]">
          {{ rhythm[item[0]] || 0 }}
        </a-descriptions-item>
      </a-descriptions>
      <div style="color: var(--color-text-3); font-size: 13px; line-height: 1.8">
        每百字按累计上屏汉字计算。改选指手动选择非首项或纠错项。连续输入包含空格确认首项和正常顶功，遇到改选、退格、断句、切换输入框或停顿超过 30 秒重新计算。<br />
        纠错提示按后续按键确认可见的候选页计数。重输和撤销只追踪 6 秒内的紧邻操作，也可能包含主动改写。
      </div>
    </a-space>
  </a-modal>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref } from "vue";
import { Message } from "@arco-design/web-vue";

const CRUMB_MAP = {
  sandbox: ["输入测试"],
  feedback: ["上屏记录"],
  staging: ["待整理句子"],
  graph: ["关联图谱"],
  l2: ["规则与词库", "二码单字"],
  l4: ["规则与词库", "四码词库"],
  l68: ["规则与词库", "三四字词"],
  typos: ["规则与词库", "屏蔽与纠错"],
  models: ["设置与维护", "模型配置"],
  strategy: ["设置与维护", "上屏策略"],
  reports: ["设置与维护", "分析报告"],
  deploy: ["设置与维护", "维护与部署"],
};

const collapsed = ref(false);
const page = ref("sandbox");
const graphTab = ref("viz");
const l2Tab = ref("context");
const typoTab = ref("words");
const currentCrumbs = computed(() => CRUMB_MAP[page.value] || ["输入测试"]);

const tablePagination = { pageSize: 12, showTotal: true, showPageSize: true, pageSizeOptions: [10, 12, 20, 50] };

const state = ref({});
const fbLevel = ref("");
const fbVerdict = ref("");
const graphQuery = ref("");
const graphView = ref("topic");
const pruneDays = ref(90);
const pruneResult = ref("");
const analyzing = ref(false);
const changingAnalysis = ref(false);
const rebuildingPolicy = ref(false);
const analysisInterval = computed(() => Number(state.value.settings?.cloud_auto_interval_sentences ?? 0));
let previousInterval = 15;
const benching = ref(false);
const testingCloud = ref(false);
const localBenchOut = ref(null);
const cloudTestOut = ref(null);
const sbBoxRef = ref(null);

let settingsSynced = false;

const form = reactive({
  local_ai_enabled: true,
  local_ai_cpu_only: false,
  local_ai_url: "http://127.0.0.1:11434",
  local_ai_model: "qwen2.5:0.5b",
  local_ai_num_ctx: 512,
  local_ai_keep_alive: "5m",
  cloud_ai_enabled: false,
  cloud_ai_base_url: "https://api.openai.com/v1",
  cloud_ai_api_key: "",
  cloud_ai_model: "gpt-4o-mini",
  cloud_auto_interval_sentences: 15,
  enabled: true,
  l2_auto_promote: false,
  auto_push_5th_key: true,
  semantic_typo_enabled: true,
  mouse_click_flush: false,
  sentence_idle_sec: 25,
  window_draft_ttl_sec: 60,
});

const newEdge = reactive({ src: "", dst: "", edge_type: "topic" });
const newL2 = reactive({ prev_word: "", word: "", trigger_code: "" });
const newSinglePush = reactive({ word: "", code: "", mode: "allow" });
const newPseudoSplit = reactive({ code4: "", head_word: "" });
const newExemptionPrefix = ref("");
const newL4 = reactive({ word: "", code: "", mode: "whitelist" });
const newL68 = reactive({ word: "", code: "" });
const newBlCode = ref("");
const newTypo = reactive({ wrong_code: "", correct_code: "", word: "" });

const localStatus = computed(() => state.value.local_ai || {});
const computeLabel = computed(() => {
  const info = localStatus.value;
  if (info.mode === "gguf") return info.device === "cuda" ? "GPU · CUDA" : "CPU 模式";
  return info.vram_mb > 0 ? `${info.vram_mb}MB 显存` : "CPU 模式";
});
const sysStatus = computed(() => state.value.system || {});
const metrics = computed(() => state.value.metrics || {});
const rhythmVisible = ref(false);
const rhythmPeriod = ref("today");
const rhythm = computed(() => state.value.rhythm?.[rhythmPeriod.value] || {});
const rhythmRates = computed(() => [
  { label: "每百字退格次数", value: rhythm.value.erase_rate, precision: 2 },
  { label: "每百字手动改选", value: rhythm.value.select_rate, precision: 2 },
  { label: "平均连续输入字数", value: rhythm.value.average, precision: 1 },
]);
const rhythmCounts = [
  ["erase_code", "编码中退格"], ["erase_text", "上屏后删除"],
  ["retype", "退码后重输"], ["select", "手动改选"],
  ["push", "顶功上屏"], ["push_retype", "顶功后删除重输"],
  ["offer", "纠错提示"], ["pick", "采纳纠错"],
  ["swap_offer", "倒序提示"], ["swap_pick", "采纳倒序纠错"],
  ["pick_undo", "采纳后撤销"], ["blocked", "纠错拦下顶功"],
  ["push_undo", "顶功后删除"], ["lookahead", "后续编码改选上屏"],
];
const typingSpeed = computed(() => state.value.typing_speed || {});
const sandbox = computed(() => state.value.sandbox || {});
const autoCommits = computed(() => state.value.auto_commits || []);
const stagingRows = computed(() => state.value.staging || []);
const sentences = computed(() => state.value.sentences || []);
const graphData = computed(() => state.value.graph || { edges: [], viz: { nodes: [], edges: [] } });
const l2Rules = computed(() => state.value.l2_rules || []);
const l4Rules = computed(() => state.value.l4_rules || []);
const l4VisibleRules = computed(() => l4Rules.value.filter((r) => r.mode !== "blacklist"));
const blacklistRules = computed(() => l4Rules.value.filter((r) => r.mode === "blacklist"));
const l68Rules = computed(() => state.value.l68_rules || []);
const typos = computed(() => state.value.typos || []);
const keyConfusions = computed(() => state.value.key_confusions || []);
const singlePushOverview = computed(() => state.value.single_push_overview || []);
const singlePushExemptions = computed(() => state.value.single_push_exemptions || []);
const pseudoSplits = computed(() => state.value.pseudo_splits || []);
const reports = computed(() => state.value.reports || []);

const pendingStgCount = computed(() => state.value.pending_staging_count || 0);
const pendingAcCount = computed(() => autoCommits.value.filter((a) => a.verdict === "pending").length);
const pendingL2Count = computed(() => l2Rules.value.filter((r) => r.status === "pending").length);

const totalSavedKeys = computed(() => {
  const m = metrics.value;
  return (m.keys_saved_l2 || 0) + (m.spaces_saved_l4 || 0) + (m.spaces_saved_l68 || 0) + (m.spaces_saved_push || 0);
});

const savedKeysSub = computed(() => {
  const m = metrics.value;
  const direct = (m.keys_saved_l2 || 0) + (m.spaces_saved_l4 || 0) + (m.spaces_saved_l68 || 0);
  return `历史直出 ${direct} · 顶功 ${m.spaces_saved_push || 0}`;
});

const savedKeysTooltip = computed(() => {
  const m = metrics.value;
  return `二码 ${m.keys_saved_l2 || 0} · 四码 ${m.spaces_saved_l4 || 0} · 长词 ${m.spaces_saved_l68 || 0} · 顶功 ${
    m.spaces_saved_push || 0
  }`;
});

const avgCpmNum = computed(() => {
  const v = Number(typingSpeed.value.avg_cpm || 0);
  return v > 0 ? v : undefined;
});

const speedSub = computed(() => {
  const peak = Number(typingSpeed.value.peak_cpm || 0);
  const chars = Number(typingSpeed.value.total_chars || 0);
  const peakStr = peak > 0 ? `${peak.toFixed(1)}` : "--";
  return `峰值 ${peakStr} · 累计 ${chars} 字`;
});

const speedTooltip = computed(() => {
  const avg = Number(typingSpeed.value.avg_cpm || 0);
  const peak = Number(typingSpeed.value.peak_cpm || 0);
  const chars = Number(typingSpeed.value.total_chars || 0);
  const bursts = Number(typingSpeed.value.active_bursts || 0);
  return `平均 ${avg > 0 ? avg.toFixed(1) : "--"} 字/分 · 峰值 ${
    peak > 0 ? peak.toFixed(1) : "--"
  } 字/分（5 秒滑动窗）· 有效连打 ${bursts} 段 · 累计 ${chars} 字`;
});

const graphSub = computed(
  () =>
    `主题 ${graphData.value.topic_edge_count || 0} · 连词 ${graphData.value.seq_edge_count || 0} · 待整理 ${
      pendingStgCount.value
    }`
);

const accuracyNum = computed(() => {
  const t1 = metrics.value.top1_commits || 0;
  const nt1 = metrics.value.non_top1_commits || 0;
  return t1 + nt1 > 0 ? Number(((t1 / (t1 + nt1)) * 100).toFixed(1)) : undefined;
});

const accuracySub = computed(() => {
  const t1 = metrics.value.top1_commits || 0;
  const nt1 = metrics.value.non_top1_commits || 0;
  return `首选 ${t1} · 其他 ${nt1}`;
});

const modelOptions = computed(() => {
  const installed = Array.isArray(localStatus.value.installed_models) ? localStatus.value.installed_models : [];
  const cur = form.local_ai_model || "qwen2.5:0.5b";
  const list = [...installed];
  if (cur && !list.includes(cur)) list.push(cur);
  return list.map((m) => ({
    value: m,
    label: installed.length && !installed.includes(m) ? `${m} (未下载)` : m,
  }));
});

const deployRows = computed(() => {
  const root = sysStatus.value.project_root || ".";
  return [
    {
      name: "小狼毫 + 雾凇大词库",
      ok: !!sysStatus.value.rime_deployed,
      statusText: sysStatus.value.preview ? "独立预览" : sysStatus.value.rime_deployed ? "已部署" : "待部署",
      cmd: `powershell -ExecutionPolicy Bypass -File "${root}\\scripts\\deploy_rime.ps1" -InstallWeasel`,
    },
    {
      name: localStatus.value.mode === "gguf" ? `本地整词模型 (${localStatus.value.model})` : "本地轻量 Ollama (qwen2.5:0.5b)",
      ok: !!(localStatus.value.reachable && localStatus.value.has_model),
      statusText: localStatus.value.reachable && localStatus.value.has_model ? "运行中" : "未启动",
      cmd: `powershell -ExecutionPolicy Bypass -File "${root}\\scripts\\setup_local_ai.ps1" -Model qwen2.5:0.5b`,
    },
    {
      name: "无边框桌面窗口",
      ok: true,
      statusText: "就绪",
      cmd: `powershell -ExecutionPolicy Bypass -File "${root}\\scripts\\open_app.ps1"`,
    },
    {
      name: "开机静默常驻",
      ok: !!sysStatus.value.autostart_enabled,
      statusText: sysStatus.value.autostart_enabled ? "已开启" : "未开启",
      cmd: `powershell -ExecutionPolicy Bypass -File "${root}\\scripts\\toggle_autostart.ps1" -Enable`,
    },
  ];
});

const graphViz = computed(() => {
  const viz = graphData.value.viz || { nodes: [], edges: [] };
  const rawNodes = viz.nodes || [];
  const rawEdges = viz.edges || [];
  const cx = 480;
  const cy = 200;
  const pos = {};
  const nodes = rawNodes.map((n, i) => {
    const ring = i < 8 ? 0 : 1;
    const idxInRing = ring === 0 ? i : i - 8;
    const countInRing = ring === 0 ? Math.min(8, rawNodes.length) : Math.max(1, rawNodes.length - 8);
    const rx = ring === 0 ? 185 : 375;
    const ry = ring === 0 ? 92 : 160;
    const angle = (2 * Math.PI * idxInRing) / countInRing - Math.PI / 2;
    const x = cx + rx * Math.cos(angle);
    const y = cy + ry * Math.sin(angle);
    const isScene = n.type === "scene";
    const label = isScene ? String(n.id).replace("scene:", "场景:") : n.id;
    const rw = Math.max(50, label.length * 15 + 20);
    const item = { id: n.id, x, y, isScene, label, rw };
    pos[n.id] = item;
    return item;
  });
  const edges = rawEdges
    .map((e) => {
      const a = pos[e.src];
      const b = pos[e.dst];
      if (!a || !b) return null;
      return {
        x1: a.x.toFixed(1),
        y1: a.y.toFixed(1),
        x2: b.x.toFixed(1),
        y2: b.y.toFixed(1),
        color: e.edge_type === "seq" ? "#165DFF" : e.edge_type === "scene" ? "#00B42A" : "#86909C",
        sw: Math.min(3, Math.max(1, Number(e.weight || 1) * 0.9)).toFixed(1),
      };
    })
    .filter(Boolean);
  return { nodes, edges };
});

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  return r.json();
}

function syncSettingsForm(s, force = false) {
  if (!s) return;
  if (!force && settingsSynced && (page.value === "models" || page.value === "strategy")) return;
  settingsSynced = true;
  form.local_ai_enabled = !!s.local_ai_enabled;
  form.local_ai_cpu_only = !!s.local_ai_cpu_only;
  form.local_ai_url = s.local_ai_url || "http://127.0.0.1:11434";
  form.local_ai_model = s.local_ai_model || "qwen2.5:0.5b";
  form.local_ai_num_ctx = Number(s.local_ai_num_ctx || 512);
  form.local_ai_keep_alive = s.local_ai_keep_alive || "5m";
  form.cloud_ai_enabled = !!s.cloud_ai_enabled;
  form.cloud_ai_base_url = s.cloud_ai_base_url || "";
  form.cloud_ai_api_key = s.cloud_ai_api_key || "";
  form.cloud_ai_model = s.cloud_ai_model || "";
  form.cloud_auto_interval_sentences = Number(s.cloud_auto_interval_sentences ?? 15);
  form.enabled = !!s.enabled;
  form.l2_auto_promote = !!s.l2_auto_promote;
  form.auto_push_5th_key = s.auto_push_5th_key !== false;
  form.semantic_typo_enabled = s.semantic_typo_enabled !== false;
  form.mouse_click_flush = !!s.mouse_click_flush;
  form.sentence_idle_sec = Number(s.sentence_idle_sec ?? 25);
  form.window_draft_ttl_sec = Number(s.window_draft_ttl_sec ?? 60);
}

async function refresh(forceSettings = false) {
  const revision = sandboxRevision;
  const url = `/api/state?verdict=${encodeURIComponent(fbVerdict.value)}&level=${encodeURIComponent(
    fbLevel.value
  )}&graph_q=${encodeURIComponent(graphQuery.value)}&graph_view=${encodeURIComponent(graphView.value)}`;
  const data = await api(url);
  if (sandboxPending || revision !== sandboxRevision) data.sandbox = state.value.sandbox;
  state.value = data;
  syncSettingsForm(data.settings, forceSettings);
}

function onSelectMenu(key) {
  page.value = key;
  if (key === "models" || key === "strategy") {
    syncSettingsForm(state.value.settings, true);
  }
}

function verdictColor(v) {
  return { pending: "orangered", approved: "green", edited: "gray", rejected: "red", blacklisted: "red" }[v] || "gray";
}

function verdictLabel(v) {
  return (
    { pending: "待确认", approved: "已确认", edited: "退格修改", rejected: "已纠正", blacklisted: "已屏蔽" }[v] || v
  );
}

function altCandidates(rec) {
  return (rec.candidates || []).filter((w) => w && w !== rec.committed).slice(0, 2);
}

function endReasonLabel(r) {
  return { punct: "标点", enter: "回车", mouse_click: "鼠标点击", window_switch: "切屏超时", idle: "停顿" }[r] || r;
}

function sentenceSourceLabel(s) {
  return { cloud_cleaned: "云端整理", local_cleaned: "本地整理", cleaned: "已整理" }[s] || s || "已整理";
}

function sceneLabel(s) {
  return { general: "通用", chat: "聊天", code: "代码", writing: "写作" }[s] || s || "通用";
}

function sourceLabel(s) {
  return (
    {
      user_locked: "手动添加",
      user: "手动添加",
      manual: "手动添加",
      dashboard: "控制台",
      cloud_ai: "云端分析",
      local_ai: "本地模型",
      auto_promoted: "自动学习",
      auto: "自动统计",
      stats: "词频统计",
      retype_learned: "退格学习",
      undo_learned: "撤回学习",
      semantic_typo: "语义纠错",
      habit: "个人习惯",
      feedback: "上屏反馈",
      seed: "默认预设",
    }[s] || s || "—"
  );
}

function reasonLabel(r) {
  return (
    {
      l2_single: "二码单字",
      l2_live: "二码预测",
      l2_graph_ai: "二码预测",
      l4_whitelist: "常用词",
      l4_unique: "唯一词",
      l4_graph_ai: "图谱预测",
      l4_habit: "个人习惯",
      l4_typo: "误敲纠错",
      l68_rule: "固定长词",
      l68_unique: "唯一长词",
      typo_auto: "误敲纠错",
    }[r] || r || "—"
  );
}

async function sendFb(event_id, verdict, corrected_to) {
  await api("/api/feedback", { method: "POST", body: JSON.stringify({ event_id, verdict, corrected_to }) });
  Message.success("已同步");
  refresh();
}

async function addL2() {
  const res = await api("/api/l2-rules", { method: "POST", body: JSON.stringify(newL2) });
  if (res.ok) {
    newL2.prev_word = newL2.word = newL2.trigger_code = "";
    Message.success("已添加二码单字规则");
    refresh();
  } else {
    Message.error(res.error || "添加失败");
  }
}

async function setL2Status(rule_key, status) {
  await api("/api/l2-rules/status", { method: "POST", body: JSON.stringify({ rule_key, status }) });
  Message.success("已更新");
  refresh();
}

async function delL2(rk) {
  await api("/api/l2-rules/" + encodeURIComponent(rk), { method: "DELETE" });
  refresh();
}

async function addSinglePush() {
  const res = await api("/api/single-push", { method: "POST", body: JSON.stringify(newSinglePush) });
  if (res.ok) {
    newSinglePush.word = newSinglePush.code = "";
    Message.success("已更新单字顶功规则");
    refresh();
  } else {
    Message.error(res.error || "保存失败");
  }
}

async function toggleSinglePush(rec, mode) {
  const res = await api("/api/single-push", {
    method: "POST",
    body: JSON.stringify({ code: rec.code, word: rec.word || "", mode }),
  });
  if (res.ok) {
    Message.success(mode === "block" ? "已屏蔽该单字顶功" : "已允许该单字参与顶功");
    refresh();
  }
}

async function delSinglePush(code) {
  await api("/api/single-push/" + encodeURIComponent(code), { method: "DELETE" });
  Message.success("已恢复自动统计");
  refresh();
}

async function addPseudoSplit() {
  const res = await api("/api/pseudo-splits", { method: "POST", body: JSON.stringify(newPseudoSplit) });
  if (res.ok) {
    newPseudoSplit.code4 = newPseudoSplit.head_word = "";
    Message.success("已添加伪词拆解规则");
    refresh();
  } else {
    Message.error(res.error || "请填写4码与1字首字");
  }
}

async function delPseudoSplit(code4) {
  await api("/api/pseudo-splits/" + encodeURIComponent(code4), { method: "DELETE" });
  refresh();
}

async function addExemption() {
  const p3 = newExemptionPrefix.value.trim();
  if (!p3) return;
  const res = await api("/api/single-push-exemptions", { method: "POST", body: JSON.stringify({ prefix3: p3 }) });
  if (res.ok) {
    newExemptionPrefix.value = "";
    Message.success("已添加碰撞保护前缀");
    refresh();
  } else {
    Message.error("请输入 3 位字母前缀");
  }
}

async function delExemption(p3) {
  await api("/api/single-push-exemptions/" + encodeURIComponent(p3), { method: "DELETE" });
  refresh();
}

async function addL4() {
  const res = await api("/api/l4-rules", { method: "POST", body: JSON.stringify(newL4) });
  if (res.ok) {
    newL4.word = newL4.code = "";
    Message.success("已保存");
    refresh();
  } else {
    Message.error(res.error || "保存失败");
  }
}

async function addBlacklist() {
  const c = newBlCode.value.trim();
  if (!c) return;
  await api("/api/l4-rules", { method: "POST", body: JSON.stringify({ code: c, mode: "blacklist", word: "" }) });
  newBlCode.value = "";
  Message.success("已加入屏蔽列表");
  refresh();
}

async function delL4(c) {
  await api("/api/l4-rules/" + encodeURIComponent(c), { method: "DELETE" });
  refresh();
}

async function addL68() {
  const res = await api("/api/l68-rules", { method: "POST", body: JSON.stringify(newL68) });
  if (res.ok) {
    newL68.word = newL68.code = "";
    Message.success("已保存");
    refresh();
  } else {
    Message.error(res.error || "仅支持不可拆三字/四字词");
  }
}

async function delL68(c) {
  await api("/api/l68-rules/" + encodeURIComponent(c), { method: "DELETE" });
  refresh();
}

async function addTypo() {
  await api("/api/typos", { method: "POST", body: JSON.stringify(newTypo) });
  newTypo.wrong_code = newTypo.correct_code = newTypo.word = "";
  Message.success("已添加纠错");
  refresh();
}


async function delTypo(record) {
  const query = new URLSearchParams({ correct_code: record.correct_code, word: record.word });
  await api("/api/typos/" + encodeURIComponent(record.wrong_code) + "?" + query, { method: "DELETE" });
  refresh();
}

async function delKeyConfusion(rec) {
  const path = `${encodeURIComponent(rec.pos_role)}/${encodeURIComponent(rec.wrong_key)}/${encodeURIComponent(
    rec.right_key
  )}`;
  await api("/api/key-confusions/" + path, { method: "DELETE" });
  refresh();
}

async function addEdge() {
  const res = await api("/api/graph/edges", {
    method: "POST",
    body: JSON.stringify({ ...newEdge, weight: 1.5 }),
  });
  if (res.ok) {
    newEdge.src = newEdge.dst = "";
    Message.success("已添加词语关联");
    refresh();
  }
}

async function delEdge(src, dst, edge_type) {
  await api("/api/graph/edges/delete", { method: "POST", body: JSON.stringify({ src, dst, edge_type }) });
  refresh();
}

async function discardStg(id) {
  const res = await api("/api/staging/discard", { method: "POST", body: JSON.stringify({ id }) });
  if (res.ok && res.state) state.value = res.state;
  Message.success("已忽略该条句子");
}

async function clearStaging() {
  const res = await api("/api/staging/clear", { method: "POST", body: "{}" });
  if (res.ok && res.state) state.value = res.state;
  Message.success("已清空待整理列表");
}

async function toggleAnalysis(enabled) {
  if (changingAnalysis.value) return;
  if (analysisInterval.value > 0) previousInterval = analysisInterval.value;
  changingAnalysis.value = true;
  try {
    const interval = enabled ? previousInterval : 0;
    const res = await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({ cloud_auto_interval_sentences: interval }),
    });
    if (!res.ok) throw new Error();
    state.value.settings.cloud_auto_interval_sentences = interval;
    form.cloud_auto_interval_sentences = interval;
    Message.success(enabled ? `每 ${interval} 句整理一次` : "已切换到手动整理，选词与纠错继续学习");
  } catch {
    Message.error("未能切换整理方式，请重试");
  } finally {
    changingAnalysis.value = false;
  }
}

async function rebuildPolicy() {
  rebuildingPolicy.value = true;
  try {
    const res = await api("/api/policy/rebuild", { method: "POST", body: "{}" });
    if (!res.ok) throw new Error();
    Message.success("已重建输入策略，输入法将在下次检查时读取");
  } catch {
    Message.error("策略重建失败，请稍后重试");
  } finally {
    rebuildingPolicy.value = false;
  }
}

async function runCloudAnalysis() {
  analyzing.value = true;
  try {
    const res = await api("/api/cloud-ai/analyze", { method: "POST", body: "{}" });
    if (res.ok) {
      if (res.state) state.value = res.state;
      Message.success("整理与分析完成");
      page.value = "reports";
    }
  } finally {
    analyzing.value = false;
  }
}

async function saveSettings() {
  const res = await api("/api/settings", { method: "POST", body: JSON.stringify({ ...form }) });
  if (res.error || res.ok === false) return Message.error(res.error || "保存失败");
  Message.success("设置已保存");
  refresh(true);
}


async function benchLocalAI() {
  benching.value = true;
  localBenchOut.value = null;
  try {
    const res = await api("/api/local-ai/benchmark", {
      method: "POST",
      body: JSON.stringify({
        url: form.local_ai_url,
        model: form.local_ai_model,
        cpu_only: form.local_ai_cpu_only,
      }),
    });
    localBenchOut.value = res.ok
      ? { ok: true, text: `测速正常：${res.latency_ms}ms · ${res.output}` }
      : { ok: false, text: `连接失败：${res.error}` };
    refresh();
  } finally {
    benching.value = false;
  }
}

async function testCloudAI() {
  testingCloud.value = true;
  cloudTestOut.value = null;
  try {
    const res = await api("/api/cloud-ai/test", {
      method: "POST",
      body: JSON.stringify({
        base_url: form.cloud_ai_base_url,
        api_key: form.cloud_ai_api_key,
        model: form.cloud_ai_model,
      }),
    });
    cloudTestOut.value = res.ok
      ? { ok: true, text: `连接正常：${res.latency_ms}ms · ${res.reply}` }
      : { ok: false, text: `连接失败：${res.error}` };
  } finally {
    testingCloud.value = false;
  }
}

async function previewPrune() {
  const r = await api(`/api/prune/preview?days=${pruneDays.value}`);
  pruneResult.value = `超过 ${r.inactive_days} 天未用：低频词条 ${r.stale_words_count} 条 · 低权图谱边 ${
    r.stale_edges_count
  } 条 · 过期自动规则 ${r.stale_auto_l4_count + r.stale_auto_l68_count} 条 · 历史日志 ${
    r.old_logs_count + r.old_staging_count
  } 条`;
}

async function executePrune() {
  const r = await api("/api/prune/execute", { method: "POST", body: JSON.stringify({ days: pruneDays.value }) });
  if (r.ok) {
    const p = r.pruned;
    pruneResult.value = `已完成数据清理与压缩：低频词条 ${p.pruned_words} · 图谱边 ${p.pruned_edges} · 孤立节点 ${
      p.pruned_orphan_nodes
    } · 过期规则 ${p.pruned_auto_l4 + p.pruned_auto_l68} · 历史日志 ${p.pruned_logs + p.pruned_staging}`;
    if (r.state) state.value = r.state;
    Message.success("已完成词库清理");
  }
}

async function exportSlimDict() {
  const r = await api("/api/rime/export-slim", { method: "POST", body: "{}" });
  if (r.ok) {
    pruneResult.value = `已导出 ${r.exported_words} 个高频词条至 ${r.slim_dict}（已剔除低频冗余词库）`;
    Message.success("已导出个人精简 Rime 词库");
  }
}

async function resetAllData() {
  const r = await api("/api/system/reset", { method: "POST", body: JSON.stringify({ keep_ai_config: true }) });
  if (r.ok) {
    if (r.state) {
      state.value = r.state;
      syncSettingsForm(r.state.settings, true);
    }
    pruneResult.value = "已重置为初始状态（保留本地与云端模型配置），Rime 规则已实时同步。";
    Message.success("已重置学习数据");
  }
}

async function copyText(txt) {
  try {
    await navigator.clipboard.writeText(txt);
    Message.success("已复制命令");
  } catch {
    Message.warning("请手动选中复制");
  }
}

// Keep key ordering even when the backend is busy. Never overwrite a newer
// keystroke with a slower /state refresh or a cancelled example.
let sandboxQueue = Promise.resolve();
let sandboxPending = 0;
let sandboxRevision = 0;
let exampleRun = 0;

function sandboxAction(action, payload = {}) {
  sandboxPending++;
  sandboxRevision++;
  sandboxQueue = sandboxQueue.then(async () => {
    try {
      const res = await api(`/api/sandbox/${action}`, { method: "POST", body: JSON.stringify(payload) });
      if (!res.ok || !res.sandbox) throw new Error(res.error || "模拟输入未成功");
      state.value = { ...state.value, sandbox: res.sandbox };
      return true;
    } catch (err) {
      Message.error(err.message || "模拟输入失败");
      return false;
    } finally {
      sandboxRevision++;
      sandboxPending--;
    }
  });
  return sandboxQueue;
}

function setScene(scene) {
  exampleRun++;
  return sandboxAction("scene", { scene });
}

async function mouseSend() {
  exampleRun++;
  if (await sandboxAction("mouse-send")) Message.info(sandbox.value.last_action);
}

function sbReset() {
  exampleRun++;
  sbBoxRef.value?.focus();
  return sandboxAction("reset");
}

function onSandboxKeydown(e) {
  if (e.isComposing || e.ctrlKey || e.altKey || e.metaKey) return;
  const k = e.key;
  if (k === "Tab") {
    if (e.shiftKey || !sandbox.value.composing || !sandbox.value.candidates?.length) return;
  } else if (!(/^[a-zA-Z1-3]$/.test(k) || [" ", "Backspace", "Enter", "Escape", ",", ".", "!", "?", ";", ":", "-", "="].includes(k))) {
    return;
  }
  e.preventDefault();
  exampleRun++;
  sandboxAction("key", { key: /^[A-Z]$/.test(k) ? k.toLowerCase() : k });
}

async function playSeq(seq) {
  const run = ++exampleRun;
  sbBoxRef.value?.focus();
  if (!(await sandboxAction("reset"))) return;
  for (const key of seq) {
    if (run !== exampleRun || page.value !== "sandbox") return;
    if (!(await sandboxAction("key", { key }))) return;
    await new Promise((resolve) => setTimeout(resolve, 125));
  }
}

let timer = null;
onMounted(() => {
  refresh(true);
  timer = setInterval(() => {
    if (document.visibilityState === "visible") refresh(false);
  }, 3500);
});

onBeforeUnmount(() => {
  if (timer) clearInterval(timer);
});
</script>
