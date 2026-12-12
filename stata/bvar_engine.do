version 17.0
/* NATIVE MATA IMPLEMENTATION — NOT EXECUTED: Stata unavailable on authoring host.
   No Python/R invocation, no imported fitted coefficients. All estimates below
   are recomputed from raw monthly levels for each job's training window.
   These routines signal failures; the runner stops on structural defects and records numerical failures without dropping
   columns, imputing missing values, or silently substituting covariance models.
*/
capture mata: mata drop final_vector_to_matrix()
capture mata: mata drop final_path()
capture mata: mata drop final_native()
mata:
real matrix final_vector_to_matrix(real colvector b, real scalar q, real scalar k)
{
    real matrix B
    real scalar j
    B = J(q,k,.)
    for (j=1; j<=k; j++) B[,j] = b[((j-1)*q+1)..(j*q)]
    return(B)
}

real matrix final_path(real matrix B, real matrix Y, real scalar p,
    real scalar h, real matrix L, real scalar stochastic,
    real scalar seasonal, real scalar origin_month)
{
    real matrix history, forecasts
    real rowvector x, y
    real scalar t, lag, k, calendar_month
    history = Y
    k = cols(Y)
    forecasts = J(h,k,.)
    for (t=1; t<=h; t++) {
        x = 1
        for (lag=1; lag<=p; lag++) x = x,history[rows(history)-lag+1,]
        /* Stata monthly dates use January 1960 as zero. The exported study
           dates are nonnegative, so mod(date,12)+1 is the calendar month. */
        if (seasonal) {
            for (calendar_month=2; calendar_month<=12; calendar_month++) {
                x = x,(mod(origin_month+t,12)+1==calendar_month)
            }
        }
        y = x*B
        if (stochastic) y = y + rnormal(1,k,0,1)*L'
        if (hasmissing(y)) _error(3300)
        forecasts[t,] = y
        history = history\y
    }
    return(forecasts)
}

void final_native(string scalar variables, string scalar growthflags,
    real scalar p, real scalar lambda, real scalar window,
    real scalar holdback, real scalar horizon, string scalar kind,
    real scalar ndraws, string scalar rate_mode, real scalar rate_prior_mean,
    real scalar seasonal, real scalar minimum_responses, real scalar tuned)
{
    real matrix Z,Y,X,R,E,B,S,Si,V0,postprecision,Vn,B0,sdprior,F,paths,L,LB
    real matrix draws,Bdraw,answer,A,XX,xy,xa,ba
    real colvector bn,b0,priorprecision,si,beta,values,meanpath,months
    real rowvector growth,base
    complex rowvector eigen
    real scalar n,k,q,t,l,j,e,idx,rankx,r,windowstart,df,sd,crossscale
    real scalar n80lo,n80hi,n95lo,n95hi,nresp,radius,dynamic_end,origin_month,calendar_month
    string rowvector names
    names = tokens(variables)
    growth = strtoreal(tokens(growthflags))
    Z = st_data(.,names)
    months = st_data(.,"month_id")
    if (cols(growth)!=cols(Z)) _error(3200)
    if (window>0 & rows(Z)>window) {
        months=months[(rows(Z)-window+1)..rows(Z)]
        Z=Z[(rows(Z)-window+1)..rows(Z),]
    }
    if (hasmissing(Z)) _error(3351)
    if (rows(Z)<=holdback+2 | p<0 | (p<1 & kind!="NAIVE") | p>holdback) _error(2001)
    n = rows(Z)
    k = cols(Z)
    origin_month=months[n]
    if (seasonal & origin_month<0) _error(3300)
    if (rate_mode!="level" & rate_mode!="difference") _error(3300)
    if (rate_prior_mean<0 | rate_prior_mean>1 | rate_prior_mean>=.) _error(3300)
    if (kind!="BVAR" & (seasonal | rate_mode=="difference")) _error(3300)
    base = Z[n,]
    Y = Z[2..n,]
    for (j=1; j<=k; j++) {
        /* Tuned Python preparation rejects constant endogenous inputs even
           for AR3/NAIVE. Legacy jobs retain their original fit contract. */
        if (tuned & min(Z[,j])==max(Z[,j])) _error(506)
        if (names[j]=="m" & rate_mode=="difference") {
            Y[,j]=Z[2..n,j]-Z[1..(n-1),j]
        }
        else if (growth[j]) {
            if (min(Z[,j])<=0) _error(3300)
            if (tuned) Y[,j] = 100:*(ln(Z[2..n,j])-ln(Z[1..(n-1),j]))
            else Y[,j] = 100:*ln(Z[2..n,j]:/Z[1..(n-1),j])
        }
    }
    n = rows(Y)
    nresp=n-holdback
    dynamic_end=1+k*p
    q=dynamic_end+11*seasonal
    /* The tuned no-change benchmark shares final_core.prepare's minimum
       sample gate, despite not estimating dynamic coefficients. */
    if (tuned & kind=="NAIVE" & nresp<max((minimum_responses,16))) _error(2001)
    if (kind=="NAIVE") {
        answer = J(k,8,.)
        /* NAIVE has no fitted companion matrix. Radius 0 is the project's
           explicit stable-baseline convention, matching the Python comparator. */
        for (j=1; j<=k; j++) answer[j,]=(j,base[j],.,.,.,.,nresp,0)
        st_matrix("FINAL_result",answer)
        st_matrix("FINAL_beta",J(1,k,0))
        st_matrix("FINAL_sigma",J(k,k,0))
        return
    }
    if (kind!="AR" & nresp<max((minimum_responses,q+12))) _error(2001)
    if (kind=="AR" & nresp<max((minimum_responses,p+13))) _error(2001)
    X = J(nresp,q,1)
    R = Y[(holdback+1)..n,]
    for (l=1; l<=p; l++) X[,((l-1)*k+2)..(l*k+1)] = Y[(holdback+1-l)..(n-l),]
    if (seasonal) {
        /* Dummy row is the RESPONSE month: discard one raw level and then
           the common holdback, just as tuning_core._calendar_dummies does. */
        for (calendar_month=2; calendar_month<=12; calendar_month++) {
            X[,dynamic_end+calendar_month-1] =
                (mod(months[(holdback+2)..rows(months)],12):+1):==calendar_month
        }
    }
    if (kind=="AR") {
        B=J(q,k,0)
        for (e=1; e<=k; e++) {
            xa=J(nresp,1+p,1)
            for (l=1; l<=p; l++) xa[,l+1]=X[,1+(l-1)*k+e]
            ba=qrsolve(xa,R[,e],rankx)
            if (rankx<1+p) _error(506)
            B[1,e]=ba[1]
            for (l=1; l<=p; l++) B[1+(l-1)*k+e,e]=ba[l+1]
        }
        E=R-X*B
        S=quadcross(E,E)/(nresp-p-1)
        L=I(k)
    }
    else {
        B=qrsolve(X,R,rankx)
        if (rankx<q) _error(506)
        E=R-X*B
        df=nresp-q
        S=quadcross(E,E)/df
        L=cholesky(S)
        if (hasmissing(L)) _error(506)
    }
    si=sqrt(diagonal(S))
    /* The tuned univariate AR benchmark needs a full-rank design, but does
       not impose the BVAR covariance gate on a perfect deterministic fit. */
    if ((!tuned | kind=="BVAR") & min(si)<=0) _error(506)
    Vn=J(q*k,q*k,0)
    if (kind=="BVAR") {
        if (lambda<=0 | lambda>=.) _error(3300)
        Si=cholsolve(S,I(k))
        B0=J(q,k,0)
        sdprior=J(q,k,.)
        for (e=1; e<=k; e++) {
            sdprior[1,e]=10*si[e]
            if (!growth[e]) B0[1+e,e]=1
            if (names[e]=="m") {
                if (rate_mode=="difference") B0[1+e,e]=0
                else B0[1+e,e]=rate_prior_mean
            }
            if (seasonal) sdprior[(dynamic_end+1)..q,e]=J(11,1,10*si[e])
            for (l=1; l<=p; l++) {
                for (j=1; j<=k; j++) {
                    idx=1+(l-1)*k+j
                    if (e==j) sdprior[idx,e]=lambda/l
                    else sdprior[idx,e]=lambda*.5*si[e]/si[j]/l
                }
            }
        }
        b0=vec(B0)
        priorprecision=1:/(vec(sdprior):^2)
        postprecision=diag(priorprecision)+(Si#quadcross(X,X))
        Vn=cholsolve(postprecision,I(q*k))
        bn=cholsolve(postprecision,priorprecision:*b0+vec(quadcross(X,R)*Si))
        if (hasmissing(bn) | hasmissing(Vn)) _error(506)
        B=final_vector_to_matrix(bn,q,k)
    }
    else if (kind!="VAR" & kind!="AR") _error(3300)
    F=final_path(B,Y,p,horizon,L,0,seasonal,origin_month)
    A=J(k*p,k*p,0)
    /* Deterministic month indicators are excluded from dynamic roots. */
    A[1..k,]=B[2..dynamic_end,]'
    if (p>1) A[(k+1)..(k*p),1..(k*(p-1))]=I(k*(p-1))
    eigen=eigenvalues(A)
    radius=max(abs(eigen))
    answer=J(k,8,.)
    for (j=1; j<=k; j++) {
        if (names[j]=="m" & rate_mode=="difference") answer[j,2]=base[j]+sum(F[,j])
        else if (growth[j]) answer[j,2]=base[j]*exp(sum(F[,j])/100)
        else answer[j,2]=F[horizon,j]
        answer[j,1]=j
        answer[j,7]=nresp
        answer[j,8]=radius
    }
    if (kind=="BVAR" & ndraws>0) {
        LB=cholesky((Vn+Vn')/2)
        if (hasmissing(LB)) _error(506)
        draws=J(ndraws,k,.)
        for (r=1; r<=ndraws; r++) {
            beta=bn+LB*rnormal(q*k,1,0,1)
            Bdraw=final_vector_to_matrix(beta,q,k)
            paths=final_path(Bdraw,Y,p,horizon,L,1,seasonal,origin_month)
            for (j=1; j<=k; j++) {
                if (names[j]=="m" & rate_mode=="difference") draws[r,j]=base[j]+sum(paths[,j])
                else if (growth[j]) draws[r,j]=base[j]*exp(sum(paths[,j])/100)
                else draws[r,j]=paths[horizon,j]
            }
        }
        if (hasmissing(draws)) _error(3300)
        /* Type-1 empirical quantiles. These need not equal NumPy defaults. */
        n80lo=max((1,ceil(.1*ndraws)))
        n80hi=min((ndraws,ceil(.9*ndraws)))
        n95lo=max((1,ceil(.025*ndraws)))
        n95hi=min((ndraws,ceil(.975*ndraws)))
        for (j=1; j<=k; j++) {
            values=sort(draws[,j],1)
            answer[j,3..6]=(values[n80lo],values[n80hi],values[n95lo],values[n95hi])
        }
    }
    if (hasmissing(answer[,2])) _error(3300)
    st_matrix("FINAL_result",answer)
    st_matrix("FINAL_beta",B)
    st_matrix("FINAL_sigma",S)
}
end
