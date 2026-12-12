# ProPublica Required Information

## Dec 2026
Hi, they publish the IRS Report called the 990 form, 
which is for nonprofits and would cover the university endowments 
and other retirement funds as long as they are nonprofits. 
I was hoping to find a way to pull those to scrub for investments. 
The form shows the following:


Financial information: 
Revenue/ 
Expenses/ 
Assets/ 
Grants
Schedule D - Types of assets invested in
Schedule R - Venture Capital and Private Equity Funds
Partnerships / Joint Ventures / Controlled entities
Ownership & disclosure thresholds

Schedule D and Schedule R are what I usually use for my research but 
the whole form is good to go through. 
Schedule R shows funds they have invested in as 
Limited Partners. 
That helps us connect Princeton to the VC we know are complicit.

## PP Nonprofit API


[ProPublica Nonprofits API](https://projects.propublica.org/nonprofits/api)

## Princeton Page on ProPublica

[Princeton ProPublica Page](https://projects.propublica.org/nonprofits/organizations/210634501)


### Princeto 990 Form

[Princeton ProPublica 990 Form](https://projects.propublica.org/nonprofits/organizations/210634501/202611349349307136/full)




#### Curl Requests

curl https://projects.propublica.org/nonprofits/api/v2/search.json?q=propublica




#### API Examples

[Pro Publica API Github Example](https://gist.github.com/mtigas/69736b755e7422204694)


## Running the App

```
cd ~/Apps/data_annotate/pro_publica
uv sync
uv run pp990 serve     # UI at http://127.0.0.1:7860/ui, API docs at /docs
```




