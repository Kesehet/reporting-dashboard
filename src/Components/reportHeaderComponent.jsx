import { Calendar } from 'primereact/calendar';

import '../Styles/analyticsRep.css';
import '../Styles/header.css';
import AuthorizationService from '../Services/AuthorizationService';
import { Dropdown } from 'primereact/dropdown';

const ReportHeaderComponent = ( dates, setDates, CorBFilter, setCorBFilter, setPage ) => {
    const items = [
                {
                    label : 'All Filters Table',
                    icon: 'pi pi-search',
                    pageId: 'All Filters Table',
                    section: "Basic",
                },
                {
                    label: 'Transaction Logger',
                    icon: 'pi pi-search',
                    pageId: 'Transaction Logger',
                    section: "Basic"
                },
                {
                    label: 'All Transactions',
                    icon: 'pi pi-table',
                    pageId: 'All Transactions',
                    section: "Basic",
                },
                {
                    label: 'In_Branch Originated Report',
                    icon: 'pi pi-building',
                    pageId: 'BOR',
                    section: "Reports",
                },
                {
                    label: 'Business Deposits and Loans Report',
                    icon: 'pi pi-briefcase',
                    pageId: 'Business Deposit Reports',
                    section: "Reports",
                },
                {
                    label: 'Abandonment Report',
                    icon: 'pi pi-ban',
                    pageId: 'Abandonment Report',
                    section: "Reports",
                },
                
                {
                    label: 'PennState University Banking Reports',
                    icon: 'pi pi-building',
                    pageId: 'PennState University Banking Reports',
                    section: "Reports",
                },
                
                {
                    label: 'Bot Generated Reports',
                    icon: 'pi pi-android',
                    pageId: 'Bot Generated Reports',
                    section: "Reports",
                },
                // Business Account Summary
                {
                    label: 'Business Accounts Summary',
                    icon: 'pi pi-briefcase',
                    pageId: 'Business Accounts Summary',
                    section: "Reports",
                },
                {
                    label: "Payment Switch Reports",
                    icon: 'pi pi-credit-card',
                    pageId: 'Payment Switch Reports',
                    section: "Loans & Deposits Reports",
                },
                {
                     label: 'Spot And Current Balance Amounts',
                    icon: 'pi pi-download',
                    pageId: 'Spot And Current Balance Amounts',
                    section: "Loans & Deposits Reports",
                },
                {
                    label: 'Loan Commitments',
                    icon: 'pi pi-credit-card',
                    pageId: 'Loan Commitments',
                    section: "Loans & Deposits Reports",
                },                
                {
                    label: 'Direct Deposit Switch',
                    icon: 'pi pi-credit-card',
                    pageId: 'Direct Deposit Switch',
                    section: "Loans & Deposits Reports",
                },                
                {
                    
                    label: 'Customer Document Center',
                    icon: 'pi pi-file',
                    pageId: 'Customer Document Center',
                    section: "Document Center",
                },
                {
                    label: 'Manual Review Report',
                    icon: 'pi pi-table',
                    pageId: 'Manual Review Report',
                    section: 'Reports',
                },
                {
                    label: 'OPPIQ Report',
                    icon: 'pi pi-table',
                    pageId: 'OPPIQ Report',
                    section: "Reports",
                },
                {
                    label: 'Analytics',
                    icon: 'pi pi-chart-line',
                    pageId: 'Graphs',
                    section: "YTD & Quarterly Analytics",
                },
                {
                    label: 'Declined Report',
                    icon: 'pi pi-times',
                    pageId: 'Declined Report',
                    section: "Customer & Product Reports",
                },   
                {
                    label: 'E-Delivery Report',
                    icon: 'pi pi-user-minus',
                    pageId: 'E-Delivery Report',
                    section: "Reports",
                },
                {
                    label: 'E Delivery Report LOB',
                    icon: 'pi pi-user-minus',
                    pageId: 'E Delivery Report LOB',
                    section: "Reports",
                },
                {
                    label: 'New vs Existing Customers',
                    icon: 'pi pi-user-plus',
                    pageId: 'New vs Exisitng Customers',
                    section: "Customer & Product Reports",
                },
                {
                    label: 'Monthly Report',
                    icon: 'pi pi-calendar',
                    pageId: 'Monthly Report',
                    section: "Reports",
                },                
                {
                    label : 'Multi Product Reports',
                    icon: 'pi pi-th-large',
                    pageId: 'Multi Product Reports',
                    section: "Customer & Product Reports",
                }, 
                {
                    label : 'Cross Sell Reports',
                    icon: 'pi pi-th-large',
                    pageId: 'Cross Sell Reports',
                    section: "Customer & Product Reports",
                },
                {
                    label: 'Funding Type Report',
                    icon: 'pi pi-dollar',
                    pageId: 'Funding Type Report',
                    section: "Customer & Product Reports",
                },
                {
                    label: 'Lending & Deposit Control Report',
                    icon: 'pi pi-book',
                    pageId: 'Lending & Deposit Control Report',
                    section: "Customer & Product Reports",
                },
                {
                    label: 'Student Checking Report',
                    icon: 'pi pi-user',
                    pageId: 'Student Checking Report',
                    section: "Customer & Product Reports",
                },
        
                {
                    label: 'Post Processing',
                    icon: 'pi pi-cog',
                    pageId: 'Post Processing',
                    section: 'Administration',
                },
                {
                    label: 'CSV Loader Reports',
                    icon: 'pi pi-file-excel',
                    pageId: 'CSV Loader Reports',
                    section: 'Administration',
                },
                {
                    label: 'Usage Report',
                    icon: 'pi pi-chart-bar',
                    pageId: 'Usage Report',
                    section: 'Administration',
                },
                {
                    label: 'API Key',
                    icon: 'pi pi-key',
                    pageId: 'API Key',
                    section: 'Administration',
                },
                {
                    label: 'Key Rotation',
                    icon: 'pi pi-lock',
                    pageId: 'Key Rotation',
                    section: 'Administration',
                },

                
                {
                    label: 'Profile: ' + (localStorage.getItem('display_name') || 'User'),
                    icon: 'pi pi-user',
                    section: 'Basic',
                },
                {
                    label: 'Sign Out',
                    icon: 'pi pi-sign-out',
                    command: () => new AuthorizationService('', '').logout(),
                    section: 'Basic',
                },
                {
                template: () => (
                    <Calendar 
                        value={dates} 
                        onChange={(e) => setDates(e.value)} 
                        selectionMode="range" 
                        readOnlyInput 
                        hideOnRangeSelection
                        showIcon 
                        showButtonBar 
                        placeholder="Select dates" 
                        style={{ width: '200px' }}
                        className="align-right p-button-text" 
                    />
                ),
            },
            {
                template: () => (
                    <Dropdown
                            value={CorBFilter}
                            options={[
                                { label: 'All', value: 'All' },
                                { label: 'Consumer', value: 'Consumer' },
                                { label: 'Business', value: 'Business' }
                            ]}
                            onChange={(e) => setCorBFilter(e.value)}
                            placeholder="Select Consumer or Business Filter"
                            className="align-right p-button-text"
                            onSelect={(e) => setCorBFilter(e.value)}
                        />
                ),
            },
    ];

    return items.map(item => item.pageId
        ? { ...item, command: () => setPage(item.pageId) }
        : item);
};

export default ReportHeaderComponent;


