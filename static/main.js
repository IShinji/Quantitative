// --- Tab切换功能 ---
function openTab(evt, tabName) {
    let i, tabcontent, tablinks;
    tabcontent = document.getElementsByClassName("tab-content");
    for (i = 0; i < tabcontent.length; i++) {
        tabcontent[i].style.display = "none";
    }
    tablinks = document.getElementsByClassName("tab-link");
    for (i = 0; i < tablinks.length; i++) {
        tablinks[i].className = tablinks[i].className.replace(" active", "");
    }
    document.getElementById(tabName).style.display = "block";
    evt.currentTarget.className += " active";
}

let backtestChartInstance = null; // 全局变量，用于存储图表实例

document.addEventListener('DOMContentLoaded', () => {
    // --- DOM 元素获取 ---
    const stockPoolContainer = document.getElementById('stock-pool-container');
    const searchInput = document.getElementById('stock-search-input');
    const searchButton = document.getElementById('stock-search-button');
    const modal = document.getElementById('stock-modal');
    const modalHeader = document.getElementById('modal-header');
    const tabOpPlan = document.getElementById('tab-op-plan');
    const tabBacktest = document.getElementById('tab-backtest');
    const backtestSummary = document.getElementById('backtest-summary');
    const backtestChartContainer = document.getElementById('backtest-chart-container');
    const backtestDetails = document.getElementById('backtest-details');
    const closeButton = document.querySelector('.close-button');
    const pdfDownloadBtn = document.getElementById('pdf-download-btn');

    const API_BASE_URL = ''; // 使用相对路径，自动适配服务器地址

    // --- 新增：添加个股的元素 ---
    const addStockInput = document.getElementById('add-stock-input');
    const addStockButton = document.getElementById('add-stock-button');
    const autocompleteResults = document.getElementById('autocomplete-results');
    let selectedStockCode = null; // 用于存储从自动补全中选择的股票代码

    // --- 新增：任务控制和状态显示的元素 ---
    const jobControlSection = document.getElementById('job-control');
    const startJobButton = document.getElementById('start-job-btn');
    const jobStatusMessage = document.getElementById('job-status-message');
    const progressBar = document.getElementById('progress-bar');
    const progressBarInner = document.getElementById('progress-bar-inner');
    const updateTimeElement = document.getElementById('update-time');
    
    let jobStatusInterval; // 用于轮询的定时器

    // --- 初始化函数 ---
    const initApp = () => {
        setLoadingState(stockPoolContainer, '正在加载今日候选池...');
        checkInitialStatusAndLoad();
    };
    
    // 检查初始状态，决定是直接加载数据还是开始轮询
    const checkInitialStatusAndLoad = async () => {
        try {
            const response = await fetch('/api/job_status');
            if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
            const status = await response.json();
            
            jobStatusMessage.textContent = status.message;

            if (status.is_running) {
                startPolling();
            } else {
                fetchTodaysCandidates();
            }
        } catch (error) {
            console.error('Error fetching initial job status:', error);
            jobStatusMessage.textContent = '无法连接到服务器。';
        }
    };
    
    const fetchTodaysCandidates = async () => {
        try {
            const response = await fetch('/api/todays_candidates');
            if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
            const result = await response.json();
            if (result.error) {
                if (result.job_state) {
                    updateJobStatusUI(result.job_state);
                } else {
                    console.error('Error fetching candidates:', result.error);
                    jobStatusMessage.textContent = `加载失败: ${result.error}`;
                }
            } else {
                jobControlSection.style.display = 'flex';
                progressBar.style.display = 'none';
                startJobButton.classList.remove('loading');
                startJobButton.disabled = false;
                clearInterval(jobStatusInterval);
                updateTimestamp(result.timestamp);
                renderStockPool(result.data);
                if (!document.querySelector('.notification.show')) { // Avoid spamming notifications
                    showNotification('更新完成!', 'success');
                }
            }
        } catch (error) {
            console.error('Error fetching candidates:', error);
            jobStatusMessage.textContent = '加载失败';
            startJobButton.classList.remove('loading');
            startJobButton.disabled = false;
        }
    };
    
    const updateTimestamp = (isoTimestamp) => {
        if (!updateTimeElement) return;

        if (isoTimestamp) {
            const date = new Date(isoTimestamp);
            const year = date.getFullYear();
            const month = (date.getMonth() + 1).toString().padStart(2, '0');
            const day = date.getDate().toString().padStart(2, '0');
            const hours = date.getHours().toString().padStart(2, '0');
            const minutes = date.getMinutes().toString().padStart(2, '0');
            const seconds = date.getSeconds().toString().padStart(2, '0');
            updateTimeElement.textContent = `数据更新于: ${year}-${month}-${day} ${hours}:${minutes}`;
        } else {
            updateTimeElement.textContent = '数据更新于: --';
        }
    };
    
    const renderStockPool = (stocks) => {
        stockPoolContainer.innerHTML = '';
        if (!stocks || stocks.length === 0) {
            setLoadingState(stockPoolContainer, '今日无符合条件的标的');
            return;
        }
        stocks.forEach(stock => {
            const card = document.createElement('div');
            card.className = 'stock-card';
            card.dataset.code = stock.code;
            if (stock.manual) {
                card.classList.add('manual-add');
            }
            card.innerHTML = createStockCardHTML(stock);
            card.addEventListener('click', () => handleStockClick(stock.code));
            stockPoolContainer.appendChild(card);
        });
    };

    /**
     * @function createStockCardHTML
     * @description 根据股票数据生成卡片的内部HTML
     * @param {object} stock - 股票数据
     * @returns {string} - HTML字符串
     */
    const createStockCardHTML = (stock) => {
        let prob = Math.round(stock.probability);
        let probClass = 'prob-low';
        if (prob > 75) probClass = 'prob-high';
        else if (prob > 60) probClass = 'prob-medium';

        const fireIconSvg = `<svg class="fire-icon" viewBox="0 0 24 24" fill="currentColor" xmlns="http://www.w3.org/2000/svg"><path d="M13.17 1.02C11.57.62 10 1.87 10 3.54C10 6.55 12.69 9 15.5 9C18.31 9 21 6.55 21 3.54C21 1.87 19.43.62 17.83 1.02L17.66 1.09C17.07 1.28 16.5 1.84 16.34 2.61L15.95 4.54C15.76 5.48 14.94 6.18 14 6.18C13.06 6.18 12.24 5.48 12.05 4.54L11.66 2.61C11.5 1.84 10.93 1.21 10.34 1.02L10.17 1.02ZM6.5 10.5C4.57 10.5 3 12.07 3 14C3 15.93 4.57 17.5 6.5 17.5C8.43 17.5 10 15.93 10 14C10 12.07 8.43 10.5 6.5 10.5ZM17.5 10C14.47 10 12 12.47 12 15.5C12 18.53 14.47 21 17.5 21C20.53 21 23 18.53 23 15.5C23 12.47 20.53 10 17.5 10Z"></path></svg>`;

        return `
            <div class="stock-card-main">
                <div class="stock-card-header">
                    <div class="stock-name">${stock.name}</div>
                    <div class="stock-code">${stock.code}</div>
                </div>
                <div class="stock-info">
                    核心逻辑: ${stock.reason}
                </div>
            </div>
            <div class="stock-probability ${probClass}">
                <span class="probability-label">关注度</span>
                <span class="probability-value">${prob} ${fireIconSvg}</span>
            </div>
        `;
    };

    /**
     * @function prependStockToPool
     * @description 将单个股票卡片添加到列表顶部
     * @param {object} stock - 要添加的股票数据
     */
    const prependStockToPool = (stock) => {
        // 如果候选池是空的（显示着"无符合条件标的"），先清空
        if (stockPoolContainer.querySelector('.state-placeholder')) {
            stockPoolContainer.innerHTML = '';
        }

        const card = document.createElement('div');
        card.className = 'stock-card';
        card.dataset.code = stock.code;
        if (stock.manual) {
            card.classList.add('manual-add');
        }
        
        card.innerHTML = createStockCardHTML(stock);
        card.addEventListener('click', () => handleStockClick(stock.code));
        stockPoolContainer.prepend(card); // 使用prepend添加到最前面
    };

    // --- 弹窗与个股分析 (逻辑重构) ---
    const handleStockClick = async (code) => {
        if (!code) return;
        modal.style.display = 'block';
        pdfDownloadBtn.style.display = 'none';
        // 重置Tab状态到默认
        document.querySelector('.tab-link.active')?.classList.remove('active');
        document.querySelector('.tab-link[onclick*="tab-op-plan"]').classList.add('active');
        document.getElementById('tab-backtest').style.display = 'none';
        document.getElementById('tab-op-plan').style.display = 'block';
        
        const loadingMessage = `正在对 ${code} 进行终极分析...`;
        setLoadingState(modalHeader, '');
        setLoadingState(tabOpPlan, loadingMessage);
        setLoadingState(tabBacktest, loadingMessage); 
        
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), 30000); // 30秒超时

        try {
            const response = await fetch(`${API_BASE_URL}/api/stock_analysis/${code}`, { signal: controller.signal });
            clearTimeout(timeoutId);

            if (!response.ok) {
                 const errData = await response.json();
                 throw new Error(errData.error || `HTTP error! status: ${response.status}`);
            }
            const result = await response.json();
            if (result.success) {
                renderStockDetails(result.data); // 统一渲染所有数据
            } else {
                throw new Error(result.error);
            }
        } catch (error) {
            clearTimeout(timeoutId);
            let errorMessage = `分析失败: ${error.message}`;
            if (error.name === 'AbortError') errorMessage = '请求超时：服务器未在30秒内响应。';
            
            console.error('Failed to fetch stock analysis:', error);
            setErrorState(modalHeader, '');
            setErrorState(tabOpPlan, errorMessage);
            setErrorState(tabBacktest, ''); // 清空回测tab的错误信息
        }
    };
    
    // 统一渲染函数
    const renderStockDetails = (details) => {
        // 渲染头部
        modalHeader.innerHTML = `<h2>${details.name} (${details.code}) - 终极决策报告</h2>`;
        pdfDownloadBtn.href = `/api/download_pdf/${details.code}`;
        pdfDownloadBtn.style.display = 'inline-block';
        
        // 渲染操盘计划
        const opPlanHtml = details.super_op_plan ? details.super_op_plan : '<p>未能生成决策报告。</p>';
        tabOpPlan.innerHTML = opPlanHtml;

        // 渲染回测标签页
        const { backtest_stats, backtest, error_info } = details;
        if (backtest_stats && backtest_stats.count > 0) {
            // 关键修复：先重建回测tab的内部结构，再填充内容
            tabBacktest.innerHTML = `
                <div id="backtest-summary"></div>
                <div id="backtest-chart-container" class="chart-container">
                    <canvas id="backtest-chart"></canvas>
                </div>
                <div id="backtest-details"></div>
            `;
            renderBacktestSummary(backtest_stats);
            renderBacktestDetailsTable(backtest);
            renderBacktestChart(backtest);
        } else {
            const noDataMessage = error_info || '无有效的历史回测数据可供分析。';
            const messageHtml = `<div class="state-placeholder info-state"><h3>历史股性统计</h3><p>${noDataMessage}</p></div>`;
            tabBacktest.innerHTML = messageHtml;
        }
    };

    const renderBacktestSummary = (stats) => {
        const summaryHtml = `
            <h3>历史股性统计</h3>
            <div class="sentiment-grid">
                <div class="sentiment-item"><span class="sentiment-title">历史涨停次数</span><span class="sentiment-value">${stats.count}</span></div>
                <div class="sentiment-item"><span class="sentiment-title">次日上涨概率</span><span class="sentiment-value">${stats.win_rate.toFixed(1)}%</span></div>
                <div class="sentiment-item"><span class="sentiment-title">次日平均涨幅</span><span class="sentiment-value">${stats.avg_premium.toFixed(2)}%</span></div>
                <div class="sentiment-item"><span class="sentiment-title">次日平均振幅</span><span class="sentiment-value">${stats.avg_amplitude.toFixed(2)}%</span></div>
                <div class="sentiment-item"><span class="sentiment-title">最大策略回撤</span><span class="sentiment-value">${stats.max_drawdown.toFixed(2)}%</span></div>
                <div class="sentiment-item"><span class="sentiment-title">盈亏比</span><span class="sentiment-value">${stats.profit_loss_ratio.toFixed(2)}</span></div>
            </div>`;
        document.getElementById('backtest-summary').innerHTML = summaryHtml;
    };

    const renderBacktestDetailsTable = (backtestData) => {
        const detailsHtml = `
            <h3>回测详细流水</h3>
            <div class="table-container">
                <table id="backtest-table">
                    <thead><tr><th>涨停日期</th><th>次日实际表现</th><th>次日振幅</th></tr></thead>
                    <tbody>
                        ${[...backtestData].reverse().map(b => `<tr><td>${b.date}</td><td class="${parseFloat(b.actual_outcome) > 0 ? 'win' : 'loss'}">${b.actual_outcome}</td><td>${b.amplitude}</td></tr>`).join('')}
                    </tbody>
                </table>
            </div>`;
        document.getElementById('backtest-details').innerHTML = detailsHtml;
    };
    
    const renderBacktestChart = (backtestData) => {
        const chartContainer = document.getElementById('backtest-chart-container');
        if (backtestChartInstance) backtestChartInstance.destroy();
        if (!backtestData || backtestData.length === 0) {
            chartContainer.style.display = 'none';
            return;
        }
        chartContainer.style.display = 'block';
        const canvasElement = chartContainer.querySelector('canvas');
        
        const labels = ['初始'];
        const cumulativeReturn = [1.0];
        let currentReturn = 1.0;

        backtestData.forEach(item => { // 从旧到新计算累计收益
            labels.push(item.date);
            const pctChange = parseFloat(item.actual_outcome) / 100;
            currentReturn *= (1 + pctChange);
            cumulativeReturn.push(currentReturn);
        });

        const ctx = canvasElement.getContext('2d');
        backtestChartInstance = new Chart(ctx, {
            type: 'line',
            data: {
                labels: labels,
                datasets: [{
                    label: '模拟累计收益 (初始为1)',
                    data: cumulativeReturn,
                    borderColor: 'rgb(255, 111, 0)',
                    backgroundColor: 'rgba(255, 111, 0, 0.1)',
                    fill: true,
                    tension: 0.1
                }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                scales: { y: { beginAtZero: false } }
            }
        });
    };
    
    // --- 工具函数 ---
    const setLoadingState = (element, message) => {
        element.innerHTML = `<div class="state-placeholder loading-state">${message}</div>`;
    };
    const setErrorState = (element, message) => {
        element.innerHTML = `<div class="state-placeholder error-state">${message}</div>`;
    };
    const setInfoState = (element, message) => {
        element.innerHTML = `<div class="state-placeholder info-state">${message}</div>`;
    };

    /**
     * @function showNotification
     * @description 显示一个短暂的通知消息
     * @param {string} message - 要显示的消息
     * @param {string} type - 'success' or 'error'
     */
    const showNotification = (message, type = 'success') => {
        const notification = document.createElement('div');
        notification.className = `notification ${type}`;
        notification.textContent = message;
        document.body.appendChild(notification);
        setTimeout(() => {
            notification.classList.add('show');
        }, 10);
        setTimeout(() => {
            notification.classList.remove('show');
            setTimeout(() => {
                if (document.body.contains(notification)) {
                    document.body.removeChild(notification);
                }
            }, 500);
        }, 3000);
    };

    // --- 事件绑定 ---
    closeButton.addEventListener('click', () => modal.style.display = 'none');
    window.addEventListener('click', (event) => {
        if (event.target == modal) modal.style.display = 'none';
    });
    searchButton.addEventListener('click', () => handleStockClick(searchInput.value));
    searchInput.addEventListener('keypress', (event) => {
        if (event.key === 'Enter') handleStockClick(searchInput.value);
    });

    // --- 新增：添加个股的功能事件绑定 ---
    addStockInput.addEventListener('input', async () => {
        const query = addStockInput.value;
        if (query.length < 2) {
            autocompleteResults.innerHTML = '';
            autocompleteResults.style.display = 'none';
            return;
        }

        try {
            const response = await fetch(`/api/search_stocks?q=${query}`);
            const stocks = await response.json();
            
            if (stocks.length > 0) {
                autocompleteResults.innerHTML = stocks.map(stock => 
                    `<div class="autocomplete-item" data-code="${stock.ts_code}">${stock.name} (${stock.ts_code})</div>`
                ).join('');
                autocompleteResults.style.display = 'block';
            } else {
                autocompleteResults.style.display = 'none';
            }
        } catch (error) {
            console.error('Autocomplete search failed:', error);
        }
    });

    autocompleteResults.addEventListener('click', (event) => {
        if (event.target.classList.contains('autocomplete-item')) {
            const name = event.target.textContent;
            const code = event.target.dataset.code;
            addStockInput.value = name;
            selectedStockCode = code;
            autocompleteResults.innerHTML = '';
            autocompleteResults.style.display = 'none';
        }
    });

    addStockButton.addEventListener('click', async () => {
        if (!selectedStockCode) {
            showNotification('请先从列表中选择一个有效的股票', 'error');
            return;
        }

        addStockButton.disabled = true;
        addStockButton.textContent = '添加中...';

        try {
            const response = await fetch('/api/add_stock', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ code: selectedStockCode })
            });
            const result = await response.json();

            if (result.success) {
                // 移除可能存在的旧卡片
                const existingCard = stockPoolContainer.querySelector(`.stock-card[data-code="${result.data.code}"]`);
                if (existingCard) {
                    existingCard.remove();
                }
                prependStockToPool(result.data);
                showNotification(`${result.data.name} 添加成功!`, 'success');
                addStockInput.value = '';
                selectedStockCode = null;
            } else {
                throw new Error(result.error);
            }
        } catch (error) {
            console.error('Failed to add stock:', error);
            showNotification(`添加失败: ${error.message}`, 'error');
        } finally {
            addStockButton.disabled = false;
            addStockButton.textContent = '添加';
        }
    });
    
    // 隐藏自动补全列表
    document.addEventListener('click', (event) => {
        if (!addStockInput.contains(event.target) && !autocompleteResults.contains(event.target)) {
            autocompleteResults.style.display = 'none';
        }
    });

    // --- 启动APP ---
    initApp();

    // 2. 绑定事件
    startJobButton.addEventListener('click', startDataJob);

    /**
     * @function startDataJob
     * @description 向后端发送开始数据处理任务的请求
     */
    function startDataJob() {
        startJobButton.disabled = true;
        startJobButton.classList.add('loading');
        jobStatusMessage.textContent = '指令已发送';
        stockPoolContainer.innerHTML = '';
        setLoadingState(stockPoolContainer, '正在启动更新任务...');
        progressBar.style.display = 'block';
        progressBarInner.style.width = '0%';
        progressBarInner.textContent = '0%';
        jobControlSection.style.display = 'flex';

        fetch('/api/start_data_job', { method: 'POST' })
            .then(response => response.json())
            .then(data => {
                if (data.success) {
                    jobStatusMessage.textContent = '任务已启动';
                    startPolling();
                } else {
                    jobStatusMessage.textContent = `启动失败`;
                    startJobButton.disabled = false;
                    startJobButton.classList.remove('loading');
                }
            })
            .catch(error => {
                console.error('Error starting job:', error);
                jobStatusMessage.textContent = '启动时网络错误';
                startJobButton.disabled = false;
                startJobButton.classList.remove('loading');
            });
    }

    /**
     * @function startPolling
     * @description 开始轮询任务状态
     */
    function startPolling() {
        jobControlSection.style.display = 'flex';
        if (jobStatusInterval) {
            clearInterval(jobStatusInterval);
        }
        // 立即检查一次，然后设置定时器
        checkJobStatus(); 
        jobStatusInterval = setInterval(checkJobStatus, 2000);
    }
    
    // 仅检查状态并更新UI
    const checkJobStatus = async () => {
        try {
            const response = await fetch('/api/job_status');
            if (!response.ok) {
                throw new Error(`HTTP error! status: ${response.status}`);
            }
            const status = await response.json();
            updateJobStatusUI(status);
        } catch (error) {
            console.error('Error fetching job status:', error);
            jobStatusMessage.textContent = '轮询错误，已停止。';
            clearInterval(jobStatusInterval);
        }
    };

    /**
     * @function updateJobStatusUI
     * @description 根据从后端获取的状态对象更新UI，并负责停止轮询
     * @param {object} status - 状态对象
     */
    function updateJobStatusUI(status) {
        jobStatusMessage.textContent = status.message;
        if (status.is_running) {
            jobControlSection.style.display = 'flex';
            startJobButton.classList.add('loading');
            startJobButton.disabled = true;
            progressBar.style.display = 'block';
            const percentage = status.total > 0 ? (status.progress / status.total) * 100 : 0;
            progressBarInner.style.width = `${percentage}%`;
            progressBarInner.textContent = `${Math.round(percentage)}%`;
        } else {
            // 任务没在跑，停止轮询
            if (jobStatusInterval) {
                clearInterval(jobStatusInterval);
                jobStatusInterval = null;
            }
            
            startJobButton.classList.remove('loading');
            startJobButton.disabled = false;

            if (status.message.includes('结束')) {
                jobStatusMessage.textContent = '任务已结束';
                fetchTodaysCandidates();
            } else {
                jobStatusMessage.textContent = status.message || '任务已停止';
                progressBar.style.display = 'none';
            }
        }
    }
}); 